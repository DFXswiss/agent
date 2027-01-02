"""U-RUN-store and MIG-01 (runner): cluster lifecycle, migrations and the complete schema `runner`.

02-data-model.md sections 4 and 6, ADR-022. Real PostgreSQL throughout: `runner_dsn` is a fresh database of the
test server; the lifecycle test runs a real `initdb`/`pg_ctl` cluster under a test home.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import psycopg.conninfo
import pytest
from psycopg import sql

from agent_cli import pg
from agent_cli.pg import PgError
from agent_runner.errors import RunnerError
from agent_runner.host import Host
from agent_runner.identity import Device, generate_keys, load_identity, write_device, write_keys
from agent_runner.store import cluster as cluster_module
from agent_runner.store import migrate as migrate_module
from agent_runner.store.cluster import (
    AUTH_METHOD,
    DARWIN_WAL_SYNC_METHOD,
    DATABASE,
    FILES_PER_BACKEND,
    HBA,
    HBA_FILE,
    PASSFILE,
    ROLE,
    ClusterTools,
    admits_without_password,
    cluster_running,
    device_tools,
    durable_wal_sync_method,
    ensure_connections,
    ensure_device_cluster,
    ensure_durable,
    ensure_files,
    reload_config,
    require_password,
    restart_inherited,
    start_store,
    stop_store,
    store_auth,
    store_exists,
    store_password,
)
from agent_runner.store.migrate import (
    ADVISORY_LOCK,
    MIGRATIONS_DIR,
    MigrationResult,
    load_migrations,
    migrate,
)
from agent_runner.store.migration_files import NUMBER_DIGITS, version_text
from agent_runner.store.pool import open_pool

TABLES = {
    "scope_key": ["scope", "scope_id", "epoch", "key_ct", "source", "created_at", "wrapped_by", "wrapper_seq"],
    "log_entry": ["org_id", "seq", "entry_text", "entry_hash"],
    "log_head": ["org_id", "seq", "hash"],
    "platform_log_entry": ["seq", "entry_text", "entry_hash"],
    "outbox": [
        "origin_seq",
        "item_kind",
        "body_ct",
        "sealed",
        "created_at",
        "pushed_at",
        "task_tag",  # 0083_sealed_results (ADR-776 section 2a): the digest of the item's task
    ],
    "sync_state": ["key", "value"],
    "inbox_cursor": ["scope_id", "scope_seq"],
    "inbox_begin": ["scope_id", "scope_seq"],  # 20261225021500_inbox_begin (ADR-538 section 6a)
    "inbox_start": ["scope_id", "start_seq", "begun_at"],  # 20261216093000_inbox_start (ADR-538 section 6a)
    "golden": [
        "version",
        "lima_name",
        "claude_version",
        "guest_version",
        "image_digest",
        "built_at",
        "state",
        "guest_changes",  # 0058 (ADR-491): the guest contract changes of the golden's guest
        "program_versions",  # 20261228220653_golden_program_versions: the versions of the further programs
    ],
    "vm": [
        "id",
        "lima_name",
        "golden_version",
        "wg_id",
        "org_id",
        "state",
        "control_token_hash",
        "cpus",
        "memory_mib",
        "created_at",
        "assigned_at",
        "last_session_at",
        # 0044 (HOT-38, ADR-112): the task a VM of a test workgroup was made for
        "dedicated_task_id",
        # 20261214120001_vm_disk (ADR-1085 D3): the disk of the VM, for the device's disk sum
        "disk_gib",
    ],
    "session": [
        "id",
        "task_id",
        "org_id",
        "wg_id",
        "vm_id",
        "parent_id",
        "depth",
        "uid",
        "state",
        "claude_session_id",
        "model_access",
        "model_id",
        "credential_owner",
        "created_at",
        "ready_at",
        "ended_at",
        "last_prompt_at",
        # 0016 (HOT-14): the acting user of the current turn
        "turn_actor",
        "turn_open",
        # 0068_session_model_label: the access a session last ran on (the pool is no own subscription)
        "model_label",
        "model_key",
        # 0075_subagent_result_message (ADR-544, change of 2026-12-04): why the last resume began, the turn of a
        # subagent's last accepted prompt
        "resume_reason",
        "prompt_turn",
        # 0078_session_model_binding (ADR-791): the provider family and model the session is bound to, and whether
        # this device ended it for being served across families
        "bound_family",
        "bound_model_id",
        "model_crossed",
        # 20261210131326_session_turn_typed (ADR-636): the current turn holds text typed into the pane
        "turn_typed",
        # 20261211140332_session_boot_key (ADR-538 section 3, step P3): the public boot key the guest reported
        "boot_key",
        # 20261214074500_session_agent_program (ADR-1027): the agent program the session was provisioned for
        "agent_program",
        # 20261215151501_subagent_retry (#1310): the closed failure reason of a session that ended `failed` and, for a
        # start refused for capacity, the refused resource; the hub's decision about a child refused for capacity
        "failure_reason",
        "failure_detail",
        "retry_decided",
        # 20261223180457_session_held_holder (ADR-1882 amendment): the holder of the last delivery the guest may hold
        "held_holder",
        # 20261223201504_session_held_access (ADR-1882 amendment): the access kind of that holder's credential
        "held_access",
        # 20261224013500_session_held_holder_backfill (#2371): the mark of a holder the upgrade guessed
        "held_backfilled",
        # 20261227103522_session_served_record (ADR-103, ADR-1882 amendment): the record the session's order runs it on
        "served_record",
        # 20261227150500_session_held_records (ADR-103): the subscription records the session may have been served by
        "held_records",
    ],
    # 0003 (RUN-05) adds task_id, scope_seq, channel and attempts
    # 0026 (KOR-46, ADR-083) adds via_agent; 20261212065927_monitor_turn_end adds ended_at
    "prompt_delivery": [
        "event_id",
        "session_id",
        "state",
        "updated_at",
        "task_id",
        "scope_seq",
        "channel",
        "attempts",
        "via_agent",
        "ended_at",
    ],
    "operation": [
        "id",
        "session_id",
        "task_id",
        "wg_id",
        "type",
        "state",
        "params",
        "result",
        "error_code",
        "dedupe_tag",
        "attempt",
        "created_at",
        "updated_at",
        # 0004 (RUN-07): the pipeline's request, registration, decision, result event and answer
        "org_id",
        "vm_id",
        "pending_id",
        "requested_at",
        "idempotency_key",
        "local_error",
        "checked",
        "registration",
        "duplicate_of",
        "child_session_id",
        "result_event_id",
        "retryable",
        "answer",
        "answered_at",
        # 0015 (KOR-25): held operations
        "held_reason",
        "held_repo",
        "held_until",
        "held_notified_at",
        "held_ended_at",
        "held_credential",
        # 0016 (HOT-14): the acting user stamped at the receipt
        "actor_id",
        # 0019 (KOR-65): the next step of an operation held for repository access
        "held_next",
        # 0046 (ADR-110 section 6): the admission of a `dfx.debug` query
        "dfx_admitted_at",
        # 0083_sealed_results (ADR-776 section 2a): result and answer sealed with the task's key
        "result_ct",
        "answer_ct",
        # 20261210131327_operation_actor_typed (ADR-636): the operation came from a typed turn
        "actor_typed",
    ],
    "guest_cursor": ["vm_id", "journal_seq"],
    "credential_cache": ["owner_id", "kind", "version", "record"],
    "workvm": [
        "id",
        "lima_name",
        "slot",
        "scope",
        "task_id",
        "session_id",
        "requested_by",
        "implicit",
        "org_id",
        "wg_id",
        "owner_id",
        "size",
        "cpus",
        "memory_mib",
        "disk_gib",
        "image",
        "state",
        "created_at",
        "last_used_at",
        "stopped_at",
        "deleted_at",
        "delete_reason",
        # 0026 (KOR-46, ADR-083): the person whose turn requested the work VM
        "triggered_by",
        # 20261226224858_workvm_placed (ML-18): the hub's placement of a work VM on another device, with its call key
        "remote_placement",
        "remote_target",
        "remote_ticket",
        "remote_key",
        # 20261227194730_workvm_kept_placement (ML-18): the hub's placement of a work VM this device runs for it
        "placement",
        # the same migration: the newest resume the hub named for a work VM on another device
        "remote_resumed_at",
        # 20261228081500_workvm_kept_until (ML-18): until when the hub has this device keep the disk of its placement
        "kept_until",
        # 20261228101500_workvm_disk_proof (ML-18): why that disk may go, and the newest start the hub may have counted
        "disk_proof",
        "started_attempt",
    ],
    "workvm_mirror": ["workvm_id", "session_id", "root", "manifest", "updated_at"],
    "workvm_image": ["name", "state", "built_at"],
    # 20261219210959_workvm_pool_disk: the disk its clone really got
    "workvm_pool": ["lima_name", "slot", "image", "memory_mib", "state", "created_at", "ready_at", "disk_gib"],
    # 0042 (ADR-059 addendum 4): the requests that wait for a work VM slot
    "workvm_wait": ["ticket", "seq", "kind", "slot", "since", "until"],
    # 20261227132219_workvm_placement_end (ML-18): the ends of placements without a VM row, until the hub took them
    "workvm_placement_end": ["placement", "reason", "given_up_at"],
    # 20261231221100_workvm_unheard: the failures of a work VM its session did not get, for the next call
    "workvm_unheard": ["workvm_id", "kind", "message", "failed_at"],
    # 0043 (HOT-37, ADR-111): what of a session's repository directories is already in git
    # 20270101173843_git_tree_executable (ADR-4681) adds executable, NULL where the modes are not known
    "git_tree": ["session_id", "dir", "commit_sha", "repo", "branch", "files", "pushed", "updated_at", "executable"],
    # 0006 (RUN-09): the last response number of a device request
    "device_request": ["id", "kind", "user_id", "state", "updated_at", "last_seq"],
    # 0002 (RUN-04): latest profile events for the harness context of a session; 0009 (KOR-03): keyed per scope
    # 0036 (KOR-52, ADR-095) adds scope_seq (the position that decides the newest task.agent_name)
    "profile_event": ["kind", "org_id", "object_id", "event_id", "ts", "author_sig", "sealed", "scope_id", "scope_seq"],
    # 0003 (RUN-05): verified prompt events of the device's workgroups
    # 0016 (HOT-14) adds author_id
    "prompt_event": [
        "event_id",
        "org_id",
        "wg_id",
        "task_id",
        "scope_seq",
        "author_sig",
        "sealed",
        "received_at",
        "author_id",
    ],
    # 0004 (RUN-07): latest verified workgroup settings and the result events of original operations
    "workgroup_settings": ["wg_id", "org_id", "event_id", "scope_seq", "author_sig", "sealed"],
    "operation_result": ["operation_id", "event_id", "org_id", "wg_id", "author_sig", "sealed", "received_at"],
    # 0007 (RUN-08): verified events the session reads answer from
    "read_event": [
        "event_id",
        "kind",
        "org_id",
        "scope",
        "scope_id",
        "scope_seq",
        "task_id",
        "ref",
        "author_id",
        "ts",
        "received_at",
        "author_sig",
        "sealed",
    ],
    # 0005 (RUN-15): metric samples waiting for the hub
    "metric_pending": ["id", "taken_at", "samples"],
    # 0008 (RUN-14): content-free session pings handed to guests
    # 20261210102738_wait_wake: `wake` false for a ping that never wakes an idle session
    # hub_id, via: 20261231233501_ping_hub_id
    "ping": [
        *("id", "session_id", "kind", "level", "ref", "created_at", "sent_at", "delivered_at", "wake", "hub_id", "via"),
    ],
    # 20261211125621_auto_merge_attempt (ADR-695 section 10): the auto-merge attempts the watching device carried out
    "auto_merge_attempt": [
        "id",
        "task_id",
        "wg_id",
        "epoch",
        "tag",
        "outcome",
        "code",
        "created_at",
        "done_at",
        "reported_at",
        # 20261215135430_auto_merge_attempt_unclear: the head key of the head the hub ordered the attempt for
        "head_key",
        # 20261215223519_auto_merge_attempt_head_sha (ADR-1316 P5): the ordered head in the clear
        "head_sha",
    ],
    # 0010 (KOR-08, ADR-047): scope queues of the outbox
    "outbox_held": [
        "id",
        "scope",
        "scope_id",
        "item_kind",
        "event_id",
        "body_ct",
        "sealed",
        "min_epoch",
        "created_at",
        "held_at",
        "task_tag",  # 0083_sealed_results
    ],
    # 0011 (KOR-23, ADR-052): the operator's token file a session is bound to
    "operator_binding": ["session_id", "file_name", "bound_at"],
    # 20261231130500_billing_item: when the meter saw the VM first, and the runtime it has not written yet
    "billing_meter": ["vm_id", "measured_through", "began"],
    "billing_item": ["id", "body", "sharers"],  # sharers: 20261231165000_billing_item_sharers
    "operator_origin": ["session_id", "bound_at"],
    # actor_id: 0040; actor_typed: 20261210131328_continuation_actor_typed (ADR-636)
    "credit_pause": ["session_id", "org_id", "interrupted", "paused_at", "resumed_at", "actor_id", "actor_typed"],
    # 0022 (KOR-50, ADR-081 sections 2-4): used-up and refused accesses, the model pauses of main sessions
    "access_limit": ["access_key", "kind", "until", "readable", "limited_at", "identity"],
    "model_pause": [
        "session_id",
        "kind",
        "interrupted",
        "paused_at",
        "until",
        "dfx_choice",
        "from_access",
        "from_model",
        "suspended",
        "resumed_at",
        "actor_id",  # 0040 (HOT-28)
        "actor_typed",  # 20261210131328_continuation_actor_typed (ADR-636)
    ],
    # 0040 (HOT-28): the continuation prompts the platform wrote, with the person of the turn they continue;
    # 20261210131328_continuation_actor_typed (ADR-636): whether that turn was typed
    "platform_prompt": [
        "prompt_id",
        "session_id",
        "actor_id",
        "cause",
        "created_at",
        "accepted_at",
        "actor_typed",
        "ended_at",  # 20261212065927_monitor_turn_end
        # 20261214083159_conflict_fix_priority (ADR-1088): the hub's priority-1 order and its hand-over
        "priority",
        "handed_at",
        "hold_until",
        # 20261223213040_platform_prompt_refused (#2335): the guest refused the prompt; the notice an early stop's
        # continuation answers, bound until the hub took its outcome, the hub's time of a refused report, and the
        # guest's confirmation of the registration and the identity of its newest attempt (Review 2 at 25f020d)
        "refused_at",
        "notice_id",
        "notice_covers",
        "notice_turn",
        "notice_not_before",
        "notice_registered_vm",
        "notice_attempt",
        "notice_unreported",  # 20270101233000_platform_prompt_unreported (#5303): its `delivered` is not taken yet
        "notice_attempts",  # 20270102012500_platform_prompt_attempts (#5547): what each registration named
    ],
    # 0041 (FIX-02): turns a retryable model error ended and that the platform continues
    "turn_retry": [
        "session_id",
        "stop_error",
        "failed_at",
        "attempts",
        "due_at",
        "continued_at",
        "not_before",
        "not_before_seq",
        "attempts_before",
        "undecided",
        "login_attempts",
        # 20270101220500_turn_retry_bounds (ADR-4686): the ends of the continuations, and of a hold
        "chain_until",
        "class_until",
        "login_until",
        "held_until",
    ],
    # 0047 (HOT-34): workgroup VMs set aside after a failed restart, kept for the analysis
    "vm_broken": ["vm_id", "code", "marked_at"],
    # 0048 (HOT-43): the base tips the branch keeper acted on per session and pull request; 0061_keeper_findings
    # (ADR-497): the migration note of a findings notice that reached the session
    "branch_keeper": [
        "session_id",
        "repo",
        "number",
        "base_sha",
        "head_sha",
        "outcome",
        "merge_sha",
        "conflicts",
        "created_at",
        "notified_at",
        "findings",
    ],
    # 0059_moved_target (ADR-497): the last turn end of a session checked for a moved target branch as its reason;
    # 0062_moved_target_turn_start: the start of the turn that check read, confirmed by a second check
    "moved_target": ["session_id", "message_id", "final", "answers", "pulls", "updated_at", "turn_start", "confirmed"],
    # 20261223111312_session_question_rule (ADR-2194): what the newest accepted start of a main session handed its
    # guest of the hub's question rule, and what a start being prepared hands (`pending`)
    "session_question_rule": ["session_id", "reasons", "pending", "updated_at"],
    # 20261223165530_session_turn (#2310): the number of prompts a main session's guest accepted, the turn identity of
    # `session.stopped_early` and of the early-stop continuation's hand-over
    "session_turn": ["session_id", "turn", "updated_at"],
    # 20261223203015_session_question_attempt (#2335): the starts of a main session the runner prepared and its guest
    # has not acknowledged yet, each with the question rule it handed and the form of acknowledgement it expects
    "session_question_attempt": ["attempt_id", "session_id", "reasons", "ack_form", "created_at"],
    # 0054 (HOT-53): what became of the pull requests of this device's tasks and the hub's answer for their task
    "pr_outcome": [
        "operation_id",
        "outcome",
        "outcome_at",
        "checked_at",
        "epoch",
        "tag",
        "task_state",
        "waiting",
        "reported_at",
    ],
    # 0049 (ADR-320 section 4): the sealed state of a claimed orchestrator, kept for its move to another VM
    "orchestrator_state": [
        *("session_id", "pairing_id", "owner_id", "epoch", "ct", "vm_id", "saved_at"),
        "state_sha256",  # 20261212103501_orchestrator_claim (ADR-320 section 4)
    ],
    # 0023 (KOR-50, ADR-081 section 7): the sealed DFX key envelopes of an org device, the requests an issuer answered
    "dfx_key": ["org_id", "key_ref", "issuer_device_id", "envelope", "accepted_at"],
    "dfx_key_issued": ["request_id", "org_id", "device_id", "key_ref", "issued_at"],
    # tokens this device minted through the device flow (KOR-40, migration 0014)
    "github_minted": ["owner_id", "token_sha256", "minted_at"],
    # 0017 (KOR-33, ADR-072): context checkpoints, their restore and pull-request links
    "context_session": [
        "session_id",
        "task_id",
        "org_id",
        "wg_id",
        "due_at",
        "archive_sha256",
        "last_at",
        "attempts",
        "next_at",
        "restored_object_id",
        "restore_audit",
        "restore_started",
        "restore_failed",
        "checkpoint_state",  # 0034 (KOR-70, ADR-093)
        "impossible_reason",  # 0037 (HOT-24, ADR-093 addendum)
        "impossible_turns",
        "impossible_vm_id",
        "checkpoint_refs",  # 20261212201800_checkpoint_references (ADR-072 addendum 2026-12-12)
        "archive_state",
        "turn_ended",  # 20261214122509_checkpoint_turn_ended
        "due_seq",  # 20261214134542_checkpoint_request_seq
        "rest_reported",  # 20261231150500_rest_reported (ADR-4681)
        "workspace_state",
        *("terminal_attaches", "terminal_open"),  # 20270101120500_terminal_attaches (ADR-4681)
        "recheck",  # 20270101234653_rest_modes_proof (ADR-4681)
    ],
    # 0031 (KOR-57, ADR-082 section 6): the main orchestrator in a session of this device
    "orchestrator": [
        *("session_id", "pairing_id", "state", "registered_at", "handed_over_at"),
        *("claim", "claim_outcome"),  # 20261212103501_orchestrator_claim: the measured claim in the VM
        *("confirmed_vm_id", "held_vm_id", "held_since"),  # 20261226101959_orchestrator_gate: the VM that serves it
    ],
    # 20270102034527_orchestrator_session: the lasting mark of a session that is or was the main orchestrator
    "orchestrator_session": ["session_id", "marked_at"],
    # 0034 (KOR-70, ADR-093): the switch of workgroup VMs to the newest golden
    "golden_switch": ["old_vm_id", "new_vm_id", "golden_version", "switched_at"],
    "golden_switch_hold": ["vm_id", "reason", "session_key", "since", "reported_at"],  # reported_at: 0037
    # 0037 (HOT-24): the switch's attempts and the requests it took over survive restarts
    "golden_switch_attempt": ["vm_id", "kind", "count", "reason", "next_at"],
    "golden_switch_request": ["vm_id", "requested_at"],
    # 0045 (HOT-38): VMs an operator asked to replace (`agent-runner vm replace`)
    "vm_replace_request": ["vm_id", "requested_at"],
    # 0060_vm_cordon: VMs an operator closed for new sessions (`agent-runner vm cordon`)
    "vm_cordon": ["vm_id", "cordoned_at"],
    "context_object": [
        "object_id",
        "task_id",
        "session_id",
        "org_id",
        "wg_id",
        "source",
        "state",
        "manifest",
        "sig",
        "bytes",
        "uploaded",
        "attempts",
        "next_at",
        "created_at",
        "committed_at",
        "kind",
    ],
    "test_run": [
        "run_id",
        "operation_id",
        "session_id",
        "task_id",
        "org_id",
        "wg_id",
        "workvm_id",
        "kind",
        "command",
        "cwd",
        "size",
        "timeout_seconds",
        "digest",
        "state",
        "started_at",
        "ended_at",
        "result",
        "resources",  # 0056 (ADR-390): the size the run got and why
        "cpus",  # 20261214120000_vm_size_cores: the cores of the run's VM
        "placement_id",  # 20261219105701_placed_runs (ADR-1776): the attempt the hub placed the run's VM on
    ],
    # the sealed result of a run placed on this device until its source took it (ADR-1776, 20261219105701_placed_runs)
    "placed_result": [
        "placement_id",
        "operation_id",
        "session_id",
        "source",
        "sealed",
        "sig",
        "outcome",
        "kept_at",
        "keep_until",
    ],
    # 0028 (KOR-44, ADR-085): platform browser sessions
    "browser_session": [
        "browser_id",
        "operation_id",
        "session_id",
        "task_id",
        "org_id",
        "wg_id",
        "workvm_id",
        "state",
        "seq",
        "frame_seq",
        "idle_seconds",
        "url",
        "ready_ms",
        "implicit",
        "opened_at",
        "last_call_at",
        "closed_at",
        "close_reason",
    ],
    "context_pr_link": ["operation_id", "state", "attempts", "next_at", "updated_at", "epoch", "tag"],
    # every POST that may have opened a pull request (`operations.creations`, 20270101094500_creation_post)
    "creation_post": [
        "id",
        "operation_id",
        "session_id",
        "repo",
        "head",
        "base",
        "sent_at",
        "ended_at",
        "outcome",
        "pull_id",
    ],
    # who took part in a pull request: the registration of each operation (ADR-650, migration 0071_pr_involvement)
    "context_pr_involvement": ["operation_id", "state", "attempts", "waits", "next_at", "updated_at"],
    # the Telegram bridge of the hosted orchestrator: IDs, offsets, states and counters only (0077_telegram)
    "telegram_poll": [
        "owner_id",
        "session_id",
        "session_created_at",
        "record_version",
        "record_id",
        "bot_id",
        "update_offset",
        "state",
        "refused",
        "blocked",
        "reported_state",
        "reported_refused",
        "reported_blocked",
        "retired",
        "served",
        "confirmed_version",
        "linked_version",
        "linked_record",
        "updated_at",
    ],
    # `kept_at` and `told`: when a message was first kept and the words of the texts its chat got (20261224161500)
    "telegram_update": [
        "owner_id",
        "update_id",
        "state",
        "attempts",
        "event_id",
        "unknown",
        "owed",
        "updated_at",
        "kept_at",
        "told",
    ],
    "telegram_out": ["session_id", "message_id", "chat_id", "state", "parts_sent", "attempts", "next_at", "updated_at"],
    "telegram_notice": ["owner_id", "user_id", "sent_at"],
    # the questions the Telegram bridge sent as a poll or as answer buttons (ADR-993, 20261211193735_telegram_question)
    "telegram_question": [
        "owner_id",
        "chat_id",
        "message_id",
        "session_id",
        "draft_id",
        "bot_id",
        "kind",
        "poll_id",
        "sent_date",
        "texts_ct",
        "answer_update",
        "closed",
        "close_attempts",
        "created_at",
        "updated_at",
    ],
    # the last audited list of OPERATOR_GITHUB_USERS, keyed hashes only (KOR-47, migration 0022)
    "operator_github_user": ["user_hmac"],
    # the preparation of a merge commit and the workspace digests (KOR-48, migration 0027_merge_prep)
    "merge_prep": [
        "id",
        "session_id",
        "repo",
        "number",
        "branch",
        "head_sha",
        "base_sha",
        "merge_base_sha",
        "changed",
        "conflicts",
        "sides",
        "markers",
        "state",
        "commit_sha",
        "created_at",
    ],
    "workspace_state": ["session_id", "dir", "digest", "commit_sha", "branch", "updated_at", "artefacts"],
    # GitHub identities (KOR-47, migration 0017)
    "github_identity_cache": ["id", "owner_id", "owner_kind", "is_primary", "version", "record"],
    "github_selection": ["session_id", "task_id", "github_identity", "task_github_identity"],
    "github_default": ["scope", "scope_id", "identity_id"],
    # 0055 (ADR-113): the workgroups each company GitHub record is enabled for, and whether a hub sent them
    "github_enablement": ["identity_id", "wg_id"],
    "github_enablement_known": ["id"],
    # 0076_skill_settings (ADR-433): the newest settings.skills event per organization and target
    "skill_settings": ["org_id", "target_id", "event_id", "scope_seq", "author_sig", "sealed"],
    # 0026 (KOR-46, ADR-083): withdrawals this device carried out and reported
    "prompt_withdrawal": ["event_id", "withdrawn_at"],
    # 0029 (KOR-35, ADR-086): usage deltas of a session merged over 10 s
    "usage_pending": ["session_id", "item", "first_wall"],
    # 0030 (KOR-45, ADR-088 section 1): the instructions of a child session
    "subagent_instruction": [
        "operation_id",
        "child_session_id",
        "parent_session_id",
        "actor_id",
        "created_at",
        "delivered_at",
        "accepted_at",
        "ended_at",
        # 0075_subagent_result_message (ADR-544, change of 2026-12-04): the result of an instruction by transcript turn
        "turn_floor",
        "turn_ceiling",
        "ceiling_message",
        "result_message",
        # 0079_remote_children (ADR-631 section 7): the model a child placed here for a parent elsewhere requested
        "requested_model",
    ],
    # 0079_remote_children (ADR-631 section 7): children on another device than their parent
    "remote_child": [
        "session_id",
        "parent_id",
        "task_id",
        "org_id",
        "wg_id",
        "operation_id",
        "created_at",
        "state",
        "ended_at",
        # 20261215151501_subagent_retry (#1310): the first child of the chain of a subagent's attempts
        "retry_of",
        # 20270101220501_remote_child_end_ping (#5218): the ID its end was told with, and the parent's own stop
        "end_ping",
        "stop_asked",
        # 20270101220502_remote_child_end_release (#5338): whether that end was told as a release
        "end_release",
    ],
    "remote_child_event": [
        "event_id",
        "session_id",
        "kind",
        "turn_end",
        "instruction_id",
        "scope_seq",
        "author_sig",
        "sealed",
        "received_at",
    ],
    "child_params": ["event_id", "operation_id", "org_id", "wg_id", "session_id", "author_sig", "sealed", "kept_at"],
    # 0032 (KOR-69, ADR-090): subscription records fetched by ID
    "subscription_cache": ["id", "owner_id", "is_primary", "version", "record"],
    # 20261229053100_subscription_generation: when the present generation of a record stored again began
    "subscription_generation": ["id", "began", "gone_version", "gone_ts", "changed_at"],
    # 0033 (KOR-71, ADR-092): renewals not yet confirmed by the hub (ciphertext only)
    "subscription_renewal": ["id", "owner_id", "base_version", "base_record", "record", "created_at"],
    # 20261214101500_credential_renewal: renewals of an owner's own subscription login not yet confirmed by the hub
    "credential_renewal": ["owner_id", "kind", "base_version", "base_record", "record", "created_at"],
    # 20261224130100_test_run_files: the named result files of a test run kept for later runs of its task
    "test_run_files": ["run_id", "task_id", "bytes", "kept_at", "kept_until"],
    # 20261224224035_program_renewal: the same for an organization's further records, one row per record (ADR-1882)
    "program_renewal": ["id", "owner_id", "base_version", "base_record", "record", "created_at"],
    # 20261227214605_login_refusal: what a 401 of the usage endpoint already led to, per version of a login
    "login_refusal": [
        "id",
        "renewed_version",
        "refused_version",
        "refused_at",
        # 20261228005000_login_refusal_times: the time of the renewal, and the failed own login with its next try
        "renewed_at",
        "failed_version",
        "failed_blocker",
        "retry_at",
    ],
    # 20261216230556_central_kept (ADR-538 section 4b point 3): a central executor's sealed copies and pre-check items
    "central_kept_copy": [
        "operation_id",
        "session_id",
        "type",
        "result",
        "gitstate",
        "device_id",
        "boot_key",
        "due",
        "kept_at",
        "ended_at",
        "version",
    ],
    "central_kept_params": ["operation_id", "session_id", "type", "items", "kept_at"],
    # the migration of ADR-538 P4 part 6: the operations a central executor ended without running them
    "central_ended": ["operation_id", "session_id", "error_code", "ended_at"],
    # 0035 (KOR-51, ADR-094 section 3): the rights profiles of the device's sessions
    "profile_state": ["id", "section", "received_at"],
    "session_profile": ["session_id", "profile", "created_at"],
    # 0038 (KOR-74, ADR-099 section 3): the newest verified version of each mailbox record (no rollback)
    "mailbox_seen": ["id", "owner_id", "version"],
    # 0052 (ADR-325): the stock of dedicated Macs, their allocations, mirrors and erasures
    "mac_box": [
        "id",
        "name",
        "host",
        "ssh_port",
        "serial",
        "model",
        "chip",
        "cpus",
        "memory_gib",
        "disk_gib",
        "erase_method",
        "ecid",
        "state",
        "state_since",
        "host_key",
        "generation",
        "problem",
        "added_at",
    ],
    "mac": [
        "id",
        "box_id",
        "scope",
        "task_id",
        "session_id",
        "requested_by",
        "org_id",
        "wg_id",
        "owner_id",
        "triggered_by",
        "purpose",
        "account",
        "state",
        "created_at",
        "last_used_at",
        "until",
        "released_at",
        "release_reason",
        # 20261214091253_mac_booking (ADR-1106)
        "booking_id",
        "minimum_until",
        "holder_session_id",
        "holder_task_id",
        "holder_seq",
    ],
    "mac_mirror": ["mac_id", "session_id", "root", "manifest", "updated_at"],
    "mac_erase": [
        "id",
        "box_id",
        "mac_id",
        "method",
        "started_at",
        "ended_at",
        "outcome",
        "mdm_command",
        "mdm_sent_at",
        "package_command",
        # 0074_mac_erase_confirmed: when the erase's source confirmed it
        "confirmed_at",
    ],
    # 0053 (KOR-75, ADR-098 sections 3 and 4): the modes of the device's tasks, their drivers and the rate budget;
    # `turns` from 20261221181125_task_mode_turns (#1948)
    "task_mode": ["task_id", "mode", "version", "chosen_by", "way", "changed_at", "driver", "turns"],
    "mode_driver": ["task_id", "mode", "step", "counters", "next_at", "updated_at", "wake_ref"],
    "mode_rate": ["identity", "window_start", "used"],
    # 0081_task_wipe (ADR-776): the closed tasks whose traces the device has not wiped yet
    "task_wipe": ["task_id", "closed_at", "state", "reason", "attempts", "next_at", "learned"],
    # and the tasks that used each kept GitHub archive and blob (the wipe removes the ones only its task used)
    "github_archive_use": ["name", "task_id"],
    "context_blob_use": ["sha", "task_id"],
    # 0082_read_refetch (ADR-776): the scopes a wiped task's reads ask the hub for again
    "read_refetch": ["scope_id", "task_tag", "from_seq", "upto_seq", "title_seq", "agent_name_seq"],
    "read_refetch_withdrawn": ["event_tag"],
    # 0084_merge_gate_facts (ADR-776 section 4): what the merge gate reads of a wiped task, references and tags only
    "merge_gate_fact": [
        *("seq", "wg_id", "kind", "session_tag", "repo", "number", "head_sha", "outcome", "profile", "sha"),
        "created_at",
    ],
    # 20261212130515_relay_grant (ADR-538 section 3a): the session grants a central executor issued for the relay
    "relay_grant": ["grant_id", "session_id", "boot_key", "token_digest", "issued_at", "ended_at"],
    # 20261226141211_run_grant (ADR-2970): the grants a central executor issued for placed test runs
    "run_grant": [
        *("grant_id", "placement_id", "run_key", "token_digest", "used_tokens", "issued_at", "ended_at"),
    ],
    "schema_version": ["version", "name", "checksum", "applied_at"],
}
OUTBOX_KINDS = [
    "event",
    "session_transition",
    "vm_state",
    "operation_transition",
    "usage",
    "quota",
    "metrics",
    "audit",
    "wrap",
]


def uid() -> str:
    return str(uuid.uuid4())


def copy_migrations(target: Path) -> Path:
    target.mkdir()
    for path in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(path, target / path.name)
    return target


# --- migrations -------------------------------------------------------------------------------------------------


def test_migration_files() -> None:
    migrations = load_migrations()
    # numbered migrations up to the switch of ADR-504, IDs after it; 0001 is the complete schema of RUN-01
    assert (migrations[0].version, migrations[0].name) == (1, "runner")
    numbered = [m.version for m in migrations if m.version < 10**13]
    assert numbered == list(range(1, len(numbered) + 1))
    data = (MIGRATIONS_DIR / "0001_runner.sql").read_bytes()
    assert migrations[0].checksum == hashlib.sha256(data).hexdigest()
    assert ADVISORY_LOCK == 742180200


def test_mig01_applies_on_empty_schema_then_unchanged(runner_dsn: str) -> None:
    count = len(load_migrations())
    first = migrate(runner_dsn)
    assert first == MigrationResult("applied", count=count)
    assert first.line == f"applied {count}"
    second = migrate(runner_dsn)
    assert second == MigrationResult("unchanged", count=count)
    assert second.line == f"unchanged {count}"
    with psycopg.connect(runner_dsn) as conn:
        rows = conn.execute("SELECT version, name, checksum FROM runner.schema_version").fetchall()
    assert rows == [(m.version, m.name, m.checksum) for m in load_migrations()]


def test_mig01_every_table_and_column(runner_dsn: str) -> None:
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn) as conn:
        rows = conn.execute(
            "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'runner' "
            "ORDER BY table_name, ordinal_position"
        ).fetchall()
    found: dict[str, list[str]] = {}
    for table, column in rows:
        found.setdefault(table, []).append(column)
    assert found == TABLES


def test_the_wrapper_migration_drops_platform_keys_without_a_wrapper(runner_dsn: str, tmp_path: Path) -> None:
    """`0065_scope_key_wrapper` (ADR-470): a `CK` taken through the platform key before the wrapper was kept has no
    known wrapper and is deleted (the next run takes it again with its wrapper); every other key stays."""
    early = tmp_path / "early"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < "0065_":
            (early / path.name).write_bytes(path.read_bytes())
    migrate(runner_dsn, early)
    owner = uid()
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.scope_key (scope, scope_id, epoch, key_ct, source)"
            " VALUES ('cred', %s, 1, %s, 'platform'), ('cred', %s, 2, %s, 'wrap')",
            (owner, b"sealed", owner, b"sealed"),
        )
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn) as conn:
        rows = conn.execute(
            "SELECT epoch, source, wrapped_by FROM runner.scope_key WHERE scope_id = %s", (owner,)
        ).fetchall()
    assert rows == [(2, "wrap", None)]


def test_the_terminal_migration_checks_every_session_at_rest_again(runner_dsn: str, tmp_path: Path) -> None:
    """`20270101120500_terminal_attaches` (ADR-4681 section 8): the runner before may have forgotten a terminal, so a
    rest is checked again while the VM has files; without one only its report is made again, and a turn keeps all."""
    early = tmp_path / "early"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < "20270101120500_":
            (early / path.name).write_bytes(path.read_bytes())
    migrate(runner_dsn, early)
    resting, gone, working = uid(), uid(), uid()
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        for vm, state in (("vm-00000001", "stopped"), ("vm-00000002", "deleted")):
            conn.execute(
                "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
                " VALUES (%s, %s, 'g1', %s, 'x', 2, 4096)",
                (vm, f"lima-{vm}", state),
            )
        for session, vm, ended in (
            (resting, "vm-00000001", True),
            (gone, "vm-00000002", True),
            (working, "vm-00000001", False),
        ):
            ids = (session, uid(), uid(), uid())
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state)"
                " VALUES (%s, %s, %s, %s, %s, 'idle')",
                (*ids, vm),
            )
            conn.execute(
                "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, turn_ended, workspace_state,"
                " rest_reported) VALUES (%s, %s, %s, %s, %s, 'git', 'git')",
                (*ids, ended),
            )
    name = "20270101120500_terminal_attaches.sql"  # alone: 20270101234653_rest_modes_proof ends the answers `git`
    (early / name).write_bytes((MIGRATIONS_DIR / name).read_bytes())
    migrate(runner_dsn, early)
    with psycopg.connect(runner_dsn) as conn:
        rows = conn.execute(
            "SELECT session_id, terminal_open, rest_reported, workspace_state, terminal_attaches"
            " FROM runner.context_session"
        ).fetchall()
    assert {str(row[0]): row[1:] for row in rows} == {
        resting: (True, None, "git", 0),
        gone: (False, None, "git", 0),
        working: (False, "git", "git", 0),
    }


def test_the_orchestrator_mark_migration_takes_over_the_sessions_of_before(runner_dsn: str, tmp_path: Path) -> None:
    """`20270102034527_orchestrator_session`: a session that is the orchestrator at the update keeps the mark when its
    row goes later."""
    early = tmp_path / "early"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < "20270102034527_":
            (early / path.name).write_bytes(path.read_bytes())
    migrate(runner_dsn, early)
    session = uid()
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at)"
            " VALUES (%s, %s, 'ended', now())",
            (session, uid()),
        )
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn) as conn:
        rows = conn.execute("SELECT session_id::text FROM runner.orchestrator_session").fetchall()
    assert rows == [(session,)]


def test_the_rest_commits_migration_corrects_what_no_branch_names(runner_dsn: str, tmp_path: Path) -> None:
    """`20270102005317_rest_commits` (ADR-4681 section 8): the runner before recorded a checkout by ID as pushed, also
    of a commit it had made and never pushed, and answered `git` for it. A session whose VM is gone is never checked
    again, so its answer is corrected from the rows; one with a VM is checked again. A main session the runner ended in
    the middle of its turn had no rest at all: it rests now, and nothing is known of its workspace. One that ended is
    not asked, now or later, unless its checkpoint was due already, also while its VM runs: it may have been the main
    orchestrator, whose row is deleted. The one with a checkpoint due is of an organization the verified log calls not
    private, so `20270102052000_former_orchestrators` leaves its request. Red before for the running VM, also with a
    request `dropped` before."""
    early = tmp_path / "early"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < "20270102005317_":
            (early / path.name).write_bytes(path.read_bytes())
    migrate(runner_dsn, early)
    own, pushed, foreign = "1" * 40, "2" * 40, "3" * 40
    maker, pusher = uid(), uid()  # made the commits
    reader = uid()  # checked out the commit of the maker, which answers for it
    cut, working = uid(), uid()  # no end of their turn was recorded
    resting, running, waiting = uid(), uid(), uid()  # ended after their turn, the last one with a checkpoint due
    former = uid()  # ended, and its request was dropped; the row that named it the orchestrator is deleted
    rests = {  # the commit, its branch, whether it was recorded as pushed, the VM: what must be known afterwards
        maker: ((own, None, True, "deleted"), (False, "git_unsaved", False)),
        uid(): ((own, "feature", False, "deleted"), (False, "git_unsaved", False)),
        pusher: ((pushed, None, True, "deleted"), (True, "git", False)),
        reader: ((own, None, True, "deleted"), (True, "git", False)),
        uid(): ((foreign, "main", True, "stopped"), (True, "git", True)),
        cut: ((foreign, "main", True, "stopped"), (True, None, False)),
        working: ((foreign, "main", True, "stopped"), (True, "git", False)),
        resting: ((foreign, "main", True, "stopped"), (True, None, False)),
        running: ((foreign, "main", True, "running"), (True, None, False)),
        former: ((foreign, "main", True, "running"), (True, None, False)),
        waiting: ((foreign, "main", True, "stopped"), (True, "git", True)),
    }
    states = {cut: "failed", working: "working", **dict.fromkeys((resting, running, waiting, former), "stopped")}
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        vms = {"stopped": "vm-00000001", "deleted": "vm-00000002", "running": "vm-00000003"}
        for state, vm_id in vms.items():
            conn.execute(
                "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
                " VALUES (%s, %s, 'g1', %s, 'x', 2, 4096)",
                (vm_id, f"lima-{vm_id}", state),
            )
        for by, kind, result in (
            (maker, "github.commit", {"commit_sha": own}),
            (pusher, "github.commit", {"commit_sha": pushed}),
            (pusher, "github.push", {"sha": pushed}),
        ):
            conn.execute(
                "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
                " VALUES (%s, %s, %s, %s, %s, 'succeeded', '{}', %s)",
                (uid(), by, uid(), uid(), kind, json.dumps(result)),
            )
        for session, ((commit, branch, recorded, vm), _after) in rests.items():
            ids = (session, uid(), uid(), uid())
            if session == waiting:
                genesis = {"body": {"type": "genesis", "private": False}, "sig": "x"}
                conn.execute("INSERT INTO runner.log_entry VALUES (%s, 0, %s, 'x')", (ids[2], json.dumps(genesis)))
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state) VALUES (%s, %s, %s, %s, %s, %s)",
                (*ids, vms[vm], states.get(session, "idle")),
            )
            conn.execute(
                "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, turn_ended, workspace_state,"
                " rest_reported, due_at)"
                " VALUES (%s, %s, %s, %s, %s, 'git', %s, CASE WHEN %s THEN now() END)",
                (*ids, session not in (cut, working), None if session in (cut, working) else "git", session == waiting),
            )
            conn.execute(
                "INSERT INTO runner.git_tree (session_id, dir, commit_sha, repo, branch, files, pushed)"
                " VALUES (%s, 'repos/r', %s, 'o/r', %s, '', %s)",
                (session, commit, branch, recorded),
            )
        conn.execute(
            "UPDATE runner.context_session SET checkpoint_state = 'dropped', workspace_state = NULL, last_at = now()"
            " WHERE session_id = %s",
            (former,),
        )
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn) as conn:
        rows = conn.execute(
            "SELECT c.session_id::text, t.pushed, c.workspace_state, c.terminal_open, c.rest_reported"
            " FROM runner.context_session c JOIN runner.git_tree t ON t.session_id = c.session_id"
        ).fetchall()
        due = conn.execute("SELECT session_id::text FROM runner.context_session WHERE due_at IS NOT NULL").fetchall()
        # what `mark_unanswered` would ask later
        unanswered = conn.execute(
            "SELECT session_id::text FROM runner.context_session"
            " WHERE checkpoint_state = 'dropped' AND workspace_state IS NULL"
        ).fetchall()
    assert {row[0]: row[1:4] for row in rows} == {session: after for session, (_before, after) in rests.items()}
    assert {row[4] for row in rows} == {None}  # every one is reported again
    assert due == [(waiting,)]
    assert unanswered == []


def test_the_modes_migration_ends_every_proof_from_contents_alone(runner_dsn: str, tmp_path: Path) -> None:
    """`20270101234653_rest_modes_proof` (ADR-4681 section 8): no answer `git` outlasts the update. A session at rest
    whose VM exists is marked for a new check, and no time is changed for that; `git_unsaved` and the checkpoint's own
    state stay. One that ended is not asked for its old answer, and `20270102052000_former_orchestrators` ends what
    is left due of it: it may have been the main orchestrator, whose row is deleted. In an organization that the
    verified log calls not private (`open_due`, `open_dropped`) none was, so a request that is due stays. The
    migration `20270102005317_rest_commits` of the same update asks at once only the sessions whose answer was not taken
    back: each other one is checked behind the report that corrects it."""
    early = tmp_path / "early"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < "20270101234653_":
            (early / path.name).write_bytes(path.read_bytes())
    migrate(runner_dsn, early)
    resting, suspended, gone, unsaved = uid(), uid(), uid(), uid()
    ended, former, due, open_due, open_dropped = uid(), uid(), uid(), uid(), uid()
    orgs = {due: uid(), open_due: uid(), open_dropped: uid()}
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        for session, org in orgs.items():
            genesis = {"body": {"type": "genesis", "private": session == due}, "sig": "x"}
            conn.execute("INSERT INTO runner.log_entry VALUES (%s, 0, %s, 'x')", (org, json.dumps(genesis)))
        for vm, state in (("vm-00000001", "running"), ("vm-00000002", "deleted")):
            conn.execute(
                "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
                " VALUES (%s, %s, 'g1', %s, 'x', 2, 4096)",
                (vm, f"lima-{vm}", state),
            )
        for session, vm, state, answer in (
            (resting, "vm-00000001", "idle", "git"),
            (suspended, "vm-00000001", "suspended", "git"),
            (gone, "vm-00000002", "idle", "git"),
            (unsaved, "vm-00000001", "idle", "git_unsaved"),
            (ended, "vm-00000001", "stopped", "git"),
            (former, "vm-00000001", "stopped", "git"),
            (due, "vm-00000001", "stopped", "git"),
            (open_due, "vm-00000001", "stopped", "git"),
            (open_dropped, "vm-00000001", "failed", "git"),
        ):
            ids = (session, uid(), orgs.get(session, uid()), uid())
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state) VALUES (%s, %s, %s, %s, %s, %s)",
                (*ids, vm, state),
            )
            conn.execute(
                "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, turn_ended, workspace_state,"
                " rest_reported, checkpoint_state, archive_state, due_seq, last_at)"
                " VALUES (%s, %s, %s, %s, true, %s, %s, %s, %s, 7, '2027-01-01T12:00:00Z')",
                (*ids, answer, answer, answer, answer),
            )
        conn.execute(
            "UPDATE runner.context_session SET workspace_state = NULL, rest_reported = NULL,"
            " checkpoint_state = 'dropped' WHERE session_id = ANY(%s::uuid[])",
            ([former, open_dropped],),
        )
        conn.execute(
            "UPDATE runner.context_session SET workspace_state = NULL, rest_reported = NULL, due_at = last_at"
            " WHERE session_id = ANY(%s::uuid[])",
            ([due, open_due],),
        )
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn) as conn:
        rows = conn.execute(
            "SELECT c.session_id, c.workspace_state, c.rest_reported, c.checkpoint_state, c.archive_state, c.due_seq,"
            " c.due_at IS NOT NULL, c.recheck, o.session_id IS NOT NULL"
            " FROM runner.context_session c LEFT JOIN runner.orchestrator_session o ON o.session_id = c.session_id"
        ).fetchall()
        times = conn.execute("SELECT DISTINCT last_at FROM runner.context_session").fetchall()
        asked = conn.execute("SELECT session_id FROM runner.context_session WHERE terminal_open").fetchall()
    assert {str(row[0]) for row in asked} == {unsaved, open_due}
    assert {str(row[0]): row[1:] for row in rows} == {
        resting: (None, None, "dropped", "git", 8, False, True, False),
        suspended: (None, None, "dropped", "git", 8, False, True, False),
        gone: (None, None, "git", "git", 7, False, False, False),
        unsaved: ("git_unsaved", None, "git_unsaved", "git_unsaved", 7, False, False, False),
        ended: (None, None, None, "git", 8, False, False, True),
        former: (None, None, None, "git", 8, False, False, True),
        due: (None, None, "git", "git", 8, False, False, True),
        open_due: (None, None, "git", "git", 7, True, False, False),
        open_dropped: (None, None, None, "git", 7, False, False, False),
    }
    assert times == [(datetime(2027, 1, 1, 12, tzinfo=UTC),)]


FORMER: dict[str, tuple[int, str, bool, str, int | None, bool]] = {
    "a subagent": (1, "stopped", False, "private", -1, False),
    "a live main session": (0, "idle", False, "private", None, False),
    "paired when the mark came": (0, "stopped", False, "private", -1, True),
    "marked since": (0, "stopped", True, "private", 1, True),
    "stopped before the mark": (0, "stopped", False, "private", -1, True),
    "failed before the mark": (0, "failed", False, "private", -1, True),
    "stopped before, dated after": (0, "stopped", False, "private", 1, True),
    "stopped before, without a time": (0, "stopped", False, "private", None, True),
    "stopped before, its log not held": (0, "stopped", False, "unknown", -1, True),
    "stopped before, not private": (0, "stopped", False, "open", -1, False),
    "stopped before, its row written since": (0, "stopped", False, "private", -1, False),
    "stopped after the mark": (0, "stopped", True, "private", 1, False),
    "failed after the mark": (0, "failed", True, "private", 1, False),
    "stopped after, dated before": (0, "stopped", True, "private", -1, False),
    "stopped after, without a time": (0, "stopped", True, "private", None, False),
}
"""The table of 02-data-model.md (`runner.orchestrator_session`): each kind of session the migration
`20270102052000_former_orchestrators` can meet, as its depth, its state, whether that was written after the lasting mark
came, its organization by the verified log, the day of its `ended_at` counted from now, and whether the session gets or
keeps the mark and its due request ends."""
CERTAIN = frozenset({"paired when the mark came", "marked since"})
"""The kinds whose mark nobody infers, so they have it on a device of an organization itself as well."""


def _early(folder: Path, version: str) -> Path:
    """The migrations of a runner from before `version` and from before this update."""
    folder.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < version and not path.name.startswith(("20270101234653_", "20270102005317_")):
            (folder / path.name).write_bytes(path.read_bytes())
    return folder


def _former(conn: psycopg.Connection[Any], orgs: dict[str, str], ids: dict[str, str], *, after: bool) -> None:
    """The sessions of `FORMER` whose state is written now, each with a first checkpoint that is due and a request
    before it that was dropped."""
    for name, (depth, state, later, org, day, _marked) in FORMER.items():
        if later != after:
            continue
        ids[name] = uid()
        keys = (ids[name], uid(), orgs[org], uid())
        conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, depth, state, ended_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, now() + make_interval(days => %s))",
            (*keys, depth, state, day),
        )
        conn.execute(
            "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, turn_ended, due_seq, last_at,"
            " due_at, checkpoint_state) VALUES (%s, %s, %s, %s, true, 7, now(), now(), 'dropped')",
            keys,
        )


@pytest.mark.parametrize("own", [False, True], ids=["platform device", "own device"])
@pytest.mark.parametrize("at_once", [False, True], ids=["mark in force", "mark with this update"])
def test_the_former_orchestrators_migration_treats_each_kind_of_session_as_its_table_says(
    runner_dsn: str, tmp_path: Path, *, own: bool, at_once: bool
) -> None:
    """`20270102052000_former_orchestrators` on a runner that kept the lasting mark already, and on one that gets it
    with the same update (`at_once`: nothing ends in between). Red before: an ordinary session that ended under the
    lasting mark lost its first due checkpoint, first always and then when the clock had been set back, and a former
    orchestrator whose end was dated after the mark was missed. The migration changes nothing of a session without a
    mark, also not the outcome `dropped` of an earlier request."""
    migrate(runner_dsn, _early(tmp_path / "unmarked", "20270102034527_"))
    orgs = {"private": uid(), "open": uid(), "unknown": uid()}
    ids: dict[str, str] = {}
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        for org in ("private", "open"):
            genesis = json.dumps({"body": {"type": "genesis", "private": org == "private"}, "sig": "x"})
            conn.execute("INSERT INTO runner.log_entry VALUES (%s, 0, %s, 'x')", (orgs[org], genesis))
        conn.execute(
            "INSERT INTO runner.scope_key (scope, scope_id, epoch, key_ct, source) VALUES ('org', %s, 0, 'x', %s)",
            (orgs["private"], "package" if own else "wrap"),
        )
        _former(conn, orgs, ids, after=False)
        conn.execute(
            "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at)"
            " VALUES (%s, %s, 'ended', now())",
            (ids["paired when the mark came"], uid()),
        )
    touched = ids["stopped before, its row written since"]
    if at_once:
        del ids["stopped before, its row written since"]
    else:
        migrate(runner_dsn, _early(tmp_path / "marking", "20270102052000_"))
        with psycopg.connect(runner_dsn, autocommit=True) as conn:
            _former(conn, orgs, ids, after=True)
            conn.execute("INSERT INTO runner.orchestrator_session VALUES (%s, now())", (ids["marked since"],))
            conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (touched,))
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn) as conn:
        rows = conn.execute(
            "SELECT c.session_id::text, c.due_at IS NULL, c.due_seq = 8, o.session_id IS NOT NULL,"
            " c.checkpoint_state IS NULL"
            " FROM runner.context_session c LEFT JOIN runner.orchestrator_session o ON o.session_id = c.session_id"
        ).fetchall()
    found = {str(row[0]): row[1:] for row in rows}
    expected = {}
    for name in ids:
        ends = FORMER[name][-1] and (not own or name in CERTAIN)
        expected[name] = (ends, ends, ends, ends)
    assert {name: found[session] for name, session in ids.items()} == expected


def test_the_skill_settings_migration_pulls_the_org_scopes_again(runner_dsn: str, tmp_path: Path) -> None:
    """`0076_skill_settings` (ADR-433 section 1): an older runner moved its cursor past `settings.skills` events it had
    no consumer for; the org scopes start again from 0, a workgroup scope keeps its cursor."""
    early = tmp_path / "early"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < "0066_":
            (early / path.name).write_bytes(path.read_bytes())
    migrate(runner_dsn, early)
    org, wg = uid(), uid()
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        conn.execute("INSERT INTO runner.log_head VALUES (%s, 0, 'hash')", (org,))
        conn.execute("INSERT INTO runner.inbox_cursor VALUES (%s, 41), (%s, 17)", (org, wg))
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn) as conn:
        rows: dict[str, int] = dict(
            conn.execute("SELECT scope_id::text, scope_seq FROM runner.inbox_cursor").fetchall()
        )
    assert rows == {org: 0, wg: 17}


def test_the_creation_migration_keeps_what_older_operations_may_have_sent(runner_dsn: str, tmp_path: Path) -> None:
    """`20270101094500_creation_post` and `20270101124537_creation_post_repeated`: a creation of before is the `POST`
    that opened its pull request, and an operation that may have sent one without its answer is `unknown`, whatever its
    failure or its result says; one that found the pull request open at its first attempt, or that its checks refused,
    sent none. Repository, head and base are those its checks passed on; the head is GitHub's label, also of a fork."""
    early = tmp_path / "early"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < "20270101094500_":
            (early / path.name).write_bytes(path.read_bytes())
    migrate(runner_dsn, early)
    fork = {"fork": {"head": "Fork:fix"}}
    forked = json.dumps({"data": fork})
    params = {"repo": "Octo/Hello", "head": "fix", "base": "main"}
    plain, routed = json.dumps({"params": params}), json.dumps({"params": params, "data": fork})
    refused = json.dumps({"error": {"code": "rights_denied"}})
    existing = '{"number": 8, "id": 80, "existing": true}'
    cases: list[tuple[str, int, str | None, str | None, str | None, list[tuple[str, int | None]]]] = [
        ("succeeded", 1, None, '{"number": 7, "id": 70}', None, [("opened", 70)]),
        ("succeeded", 2, None, '{"number": 7, "id": 71}', forked, [("opened", 71), ("unknown", None)]),
        ("succeeded", 1, None, existing, None, []),
        ("succeeded", 2, None, existing, None, [("unknown", None)]),
        ("executing", 1, None, None, None, [("unknown", None)]),
        ("failed", 1, "timeout", None, None, [("unknown", None)]),
        ("failed", 3, "upstream_error", None, None, [("unknown", None)]),
        ("failed", 1, "rights_denied", None, refused, []),
        # a step after the `POST` failed, or GitHub's answer named no ID
        ("failed", 1, "size_exceeded", None, plain, [("unknown", None)]),
        ("succeeded", 1, None, '{"number": 7}', plain, [("unknown", None)]),
        ("succeeded", 1, None, '{"number": 7, "id": 72}', routed, [("opened", 72)]),
        # an earlier attempt failed so that a retry was worth it: its answer may have been lost
        ("failed", 2, "rights_denied", None, None, [("unknown", None)]),
        ("failed", 3, "repo_not_accessible", None, forked, [("unknown", None)]),
        ("duplicate", 1, None, None, None, []),
    ]
    idents = [uid() for _ in cases]
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        for ident, (state, attempt, error, result, checked, _posts) in zip(idents, cases, strict=True):
            conn.execute(
                "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, attempt,"
                " error_code, result, checked) VALUES (%s, %s, %s, %s, %s, 'github.create_pull_request', %s,"
                """ '{"repo": "Octo/Hello", "head": "refs/heads/fix", "base": "refs/heads/main"}', %s, %s, %s, %s)""",
                (ident, uid(), uid(), uid(), uid(), state, attempt, error, result, checked),
            )
        conn.execute(
            """UPDATE runner.operation SET result = result || '{"undecided_at": "2027-01-01T00:00:00Z"}'"""
            " WHERE (result->'existing') = 'true'::jsonb"
        )
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn) as conn:
        for ident, (*_case, checked, posts) in zip(idents, cases, strict=True):
            rows = conn.execute(
                "SELECT outcome, pull_id, repo, head, base, ended_at IS NOT NULL FROM runner.creation_post"
                " WHERE operation_id = %s ORDER BY outcome",
                (ident,),
            ).fetchall()
            head = "fork:fix" if checked in {forked, routed} else "octo:fix"
            assert rows == [(*post, "octo/hello", head, "main", True) for post in posts]
        kept = conn.execute("SELECT count(*) FROM runner.operation WHERE result ? 'undecided_at'").fetchone()
    assert kept == (0,)


def test_the_second_creation_migration_leaves_what_ran_after_the_table(runner_dsn: str, tmp_path: Path) -> None:
    """`20270101124537_creation_post_repeated` on a store that used the table already: an operation from after it sent
    what its rows say, so a failed one without a row sent none, and a kept row stays as it is."""
    early = tmp_path / "early"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < "20270101124537_":
            (early / path.name).write_bytes(path.read_bytes())
    migrate(runner_dsn, early)
    none, lost = uid(), uid()
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        for ident in (none, lost):
            conn.execute(
                "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, attempt,"
                " error_code) VALUES (%s, %s, %s, %s, %s, 'github.create_pull_request', 'failed',"
                """ '{"repo": "Octo/Hello", "head": "fix", "base": "main"}', 2, 'upstream_error')""",
                (ident, uid(), uid(), uid(), uid()),
            )
        conn.execute(
            "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at)"
            " VALUES (%s, %s, %s, 'octo/hello', 'octo:fix', 'main', now())",
            (uid(), lost, uid()),
        )
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn) as conn:
        rows = conn.execute("SELECT operation_id::text, outcome, ended_at FROM runner.creation_post").fetchall()
    assert rows == [(lost, "sent", None)]


def test_the_agent_program_migration_keeps_production_logs_readable_for_the_first_program(
    runner_dsn: str, tmp_path: Path
) -> None:
    """`20261214074500_session_agent_program` (ADR-1027): a session of the first program provisioned before the
    migration still reads production logs after it (`loki.reads.task_outside`); a session without an access yet keeps
    no program, and a row written later without one counts as outside (fail closed)."""
    from agent_runner.loki import reads  # noqa: PLC0415
    from agent_runner.loki.access import PERMITTED_ACCESS  # noqa: PLC0415
    from agent_runner.model.provision import LOG_PROGRAMS  # noqa: PLC0415

    early = tmp_path / "early"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name < "20261214074500_":
            (early / path.name).write_bytes(path.read_bytes())
    migrate(runner_dsn, early)
    org, wg, read_task, waiting_task, later_task = uid(), uid(), uid(), uid(), uid()
    insert = (
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, model_access) VALUES (%s, %s, %s, %s, %s, %s)"
    )
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        conn.execute(insert, (uid(), read_task, org, wg, "running", "subscription"))
        conn.execute(insert, (uid(), waiting_task, org, wg, "requested", None))
    migrate(runner_dsn)
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        found: dict[str, str | None] = dict(
            conn.execute("SELECT task_id::text, agent_program FROM runner.session").fetchall()
        )
        assert found == {read_task: "claude-code", waiting_task: None}
        conn.execute(insert, (uid(), later_task, org, wg, "running", "subscription"))  # no program written

    async def outside(task: str) -> bool:
        async with await psycopg.AsyncConnection.connect(runner_dsn) as conn:
            return await reads.task_outside(conn, task, PERMITTED_ACCESS, LOG_PROGRAMS)

    assert asyncio.run(outside(read_task)) is False
    assert asyncio.run(outside(waiting_task)) is True
    assert asyncio.run(outside(later_task)) is True


def test_mig01_constraints_with_fixtures(runner_dsn: str) -> None:
    migrate(runner_dsn)
    org, wg, wg2, session, task = uid(), uid(), uid(), uid(), uid()
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.scope_key (scope, scope_id, epoch, key_ct, source) VALUES "
            "('org', %s, 0, '\\x00', 'package'), ('wg', %s, 1, '\\x01', 'wrap'), ('cred', %s, 0, '\\x02', 'wrap')",
            (org, wg, uid()),
        )
        for kind in OUTBOX_KINDS:
            conn.execute(
                "INSERT INTO runner.outbox (origin_seq, item_kind, body_ct) "
                "SELECT COALESCE(MAX(origin_seq), 0) + 1, %s, '\\x00' FROM runner.outbox",
                (kind,),
            )
        conn.execute("INSERT INTO runner.log_entry VALUES (%s, 0, 'entry', 'hash')", (org,))
        conn.execute("INSERT INTO runner.log_head VALUES (%s, 0, 'hash')", (org,))
        conn.execute("INSERT INTO runner.platform_log_entry VALUES (0, 'entry', 'hash')")
        conn.execute("INSERT INTO runner.sync_state VALUES ('pushed_origin_seq', '0')")
        conn.execute("INSERT INTO runner.inbox_cursor VALUES (%s, 5)", (wg,))
        conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state) "
            "VALUES ('g1', 'golden-g1', '2.1.330', '0.1.0', 'sha256:00', 'ready')"
        )
        vm_sql = (
            "INSERT INTO runner.vm (id, lima_name, golden_version, wg_id, org_id, state, control_token_hash, cpus,"
            " memory_mib) VALUES (%s, %s, 'g1', %s, %s, %s, 'h', 4, 8192)"
        )
        conn.execute(vm_sql, ("vm-0000000a", "arp-0000000a", wg, org, "running"))
        conn.execute(vm_sql, ("vm-0000000b", "arp-0000000b", None, None, "pool"))
        conn.execute(vm_sql, ("vm-0000000c", "arp-0000000c", None, None, "pool"))
        conn.execute(vm_sql, ("vm-0000000d", "arp-0000000d", wg2, org, "deleted"))
        conn.execute(vm_sql, ("vm-0000000e", "arp-0000000e", wg2, org, "deleted"))
        conn.execute(vm_sql, ("vm-0000000f", "arp-0000000f", wg2, org, "assigning"))
        conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state) "
            "VALUES (%s, %s, %s, %s, 'vm-0000000a', 'requested')",
            (session, task, org, wg),
        )
        conn.execute(
            "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, 'pending')",
            (uid(), session),
        )
        conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params) "
            "VALUES (%s, %s, %s, %s, 'task.title', 'received', '{}')",
            (uid(), session, task, wg),
        )
        conn.execute("INSERT INTO runner.guest_cursor VALUES ('vm-0000000a', 0)")
        conn.execute("INSERT INTO runner.credential_cache VALUES (%s, 'mailbox', 1, '{}')", (uid(),))
        conn.execute(
            "INSERT INTO runner.device_request (id, kind, user_id, state) VALUES (%s, 'claude.login', %s, 'open')",
            (uid(), uid()),
        )
        assert conn.execute("SELECT MAX(origin_seq) FROM runner.outbox").fetchone() == (len(OUTBOX_KINDS),)

        refused = [
            "INSERT INTO runner.scope_key (scope, scope_id, epoch, key_ct, source)"
            " VALUES ('x', gen_random_uuid(), 0, '', 'wrap')",
            "INSERT INTO runner.scope_key (scope, scope_id, epoch, key_ct, source)"
            " VALUES ('wg', gen_random_uuid(), 0, '', 'x')",
            "INSERT INTO runner.outbox (origin_seq, item_kind, body_ct) VALUES (100, 'nope', '')",
            "INSERT INTO runner.outbox (origin_seq, item_kind, body_ct) VALUES (0, 'event', '')",
            "INSERT INTO runner.outbox (origin_seq, item_kind, body_ct) VALUES (1, 'event', '')",
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state)"
            " VALUES ('g2', 'golden-g2', 'c', 'g', 'd', 'broken')",
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES ('vm-1', 'x', 'g1', 'pool', 'h', 4, 8192)",
            "INSERT INTO runner.prompt_delivery (event_id, session_id, state)"
            " VALUES (gen_random_uuid(), gen_random_uuid(), 'lost')",
        ]
        for statement in refused:
            with pytest.raises(psycopg.errors.IntegrityError):
                conn.execute(statement.encode())
        # Several live VMs per workgroup and device (migration 0018, ADR-075 section 4); a Lima name stays unique.
        conn.execute(vm_sql, ("vm-00000010", "arp-00000010", wg, org, "stopped"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(vm_sql, ("vm-00000011", "arp-0000000a", None, None, "pool"))


def test_checksum_mismatch_is_refused(runner_dsn: str, tmp_path: Path) -> None:
    directory = copy_migrations(tmp_path / "m")
    assert migrate(runner_dsn, directory).status == "applied"
    path = directory / "0001_runner.sql"
    path.write_text(path.read_text(encoding="utf-8") + "\n-- edited\n", encoding="utf-8")
    with pytest.raises(RunnerError) as caught:
        migrate(runner_dsn, directory)
    assert (caught.value.code, caught.value.name) == ("migration_checksum_mismatch", "0001_runner")


def _next_number() -> int:
    """The next free number of the runner series: its migrations with an ID (ADR-504) take no number."""
    return max(item.version for item in load_migrations() if len(version_text(item.version)) == NUMBER_DIGITS) + 1


def test_the_next_number_leaves_the_ids_out() -> None:
    numbered = [item for item in load_migrations() if len(version_text(item.version)) == NUMBER_DIGITS]
    assert _next_number() == len(numbered) + 1 == numbered[-1].version + 1


def test_unknown_applied_version_is_refused(runner_dsn: str, tmp_path: Path) -> None:
    directory = copy_migrations(tmp_path / "m")
    following = _next_number()
    (directory / f"{following:04d}_more.sql").write_text("CREATE TABLE runner.more (id int);\n", encoding="utf-8")
    count = len(load_migrations()) + 1
    assert migrate(runner_dsn, directory) == MigrationResult("applied", count=count)
    with pytest.raises(RunnerError) as caught:
        migrate(runner_dsn)
    assert (caught.value.code, caught.value.name) == ("migration_unknown", f"{following:04d}")


def test_next_migration_applies_on_previous_schema(runner_dsn: str, tmp_path: Path) -> None:
    assert migrate(runner_dsn).status == "applied"
    directory = copy_migrations(tmp_path / "m")
    following = _next_number()
    more = directory / f"{following:04d}_more.sql"
    more.write_text("ALTER TABLE runner.sync_state ADD COLUMN note text;\n", encoding="utf-8")
    assert migrate(runner_dsn, directory) == MigrationResult("applied", count=1)
    assert migrate(runner_dsn, directory) == MigrationResult("unchanged", count=len(load_migrations()) + 1)


def test_failing_migration_reports_the_step_only(runner_dsn: str, tmp_path: Path) -> None:
    directory = copy_migrations(tmp_path / "m")
    following = _next_number()
    step = f"{following:04d}_broken"
    (directory / f"{step}.sql").write_text("CREATE TABLE runner.vm (secret_detail int);\n", encoding="utf-8")
    result = migrate(runner_dsn, directory)
    assert result == MigrationResult("failed", step=step)
    assert result.line == f"failed {step}"
    assert "secret_detail" not in result.line
    with psycopg.connect(runner_dsn) as conn:
        versions = conn.execute("SELECT version FROM runner.schema_version ORDER BY version").fetchall()
    assert versions == [(version,) for version in range(1, following)]


@pytest.mark.parametrize(
    ("files", "bad"),
    [
        (["0001_a.sql", "0003_c.sql"], "0003_c"),
        (["0002_b.sql"], "0002_b"),
        (["0001_a.sql", "0001_b.sql"], "0001_b"),
        (["1_a.sql"], "1_a.sql"),
        (["0001_A.sql"], "0001_A.sql"),
        (["0001_a.sql", "20261203101530_x.sql", "20261203101530_y.sql"], "20261203101530_y"),
        (["0001_a.sql", "02026120310153_x.sql"], "02026120310153_x.sql"),
    ],
)
def test_invalid_migration_sets(files: list[str], bad: str, tmp_path: Path) -> None:
    for name in files:
        (tmp_path / name).write_text("SELECT 1;\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("ignored", encoding="utf-8")
    with pytest.raises(RunnerError) as caught:
        load_migrations(tmp_path)
    assert (caught.value.code, caught.value.name) == ("migration_invalid", bad)


def test_an_unmet_requirement_is_invalid(tmp_path: Path) -> None:
    (tmp_path / "0001_a.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (tmp_path / "20261203101530_x.sql").write_text("-- requires: 0002_b\nSELECT 1;\n", encoding="utf-8")
    with pytest.raises(RunnerError) as caught:
        load_migrations(tmp_path)
    assert (caught.value.code, caught.value.name) == ("migration_invalid", "20261203101530_x")


def _version_type(dsn: str) -> str:
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT data_type FROM information_schema.columns"
            " WHERE table_schema = 'runner' AND table_name = 'schema_version' AND column_name = 'version'"
        ).fetchone()
    assert row is not None
    return str(row[0])


def test_id_migrations_apply_in_version_order_also_late(runner_dsn: str, tmp_path: Path) -> None:
    # ADR-504: IDs follow the numbers; an ID created earlier but merged later is applied after a newer one. The IDs
    # are later than every real one of the series.
    directory = copy_migrations(tmp_path / "m")
    count = len(load_migrations())
    (directory / "20991203101535_newer.sql").write_text("CREATE TABLE runner.id_newer (id int);\n", encoding="utf-8")
    assert migrate(runner_dsn, directory) == MigrationResult("applied", count=count + 1)
    assert _version_type(runner_dsn) == "bigint"
    (directory / "20991203101530_older.sql").write_text(
        "-- requires: 0001_runner\nCREATE TABLE runner.id_older (id int);\n", encoding="utf-8"
    )
    assert migrate(runner_dsn, directory) == MigrationResult("applied", count=1)
    with psycopg.connect(runner_dsn) as conn:
        versions = [row[0] for row in conn.execute("SELECT version FROM runner.schema_version ORDER BY version")]
    assert versions[-2:] == [20991203101530, 20991203101535]
    assert migrate(runner_dsn, directory) == MigrationResult("unchanged", count=count + 2)
    with pytest.raises(RunnerError) as caught:
        migrate(runner_dsn)
    assert (caught.value.code, caught.value.name) == ("migration_unknown", "20991203101530")


def test_an_integer_version_column_of_an_older_store_is_widened(runner_dsn: str, tmp_path: Path) -> None:
    # the store of a runner before ADR-504 knows only the numbered migrations; the IDs apply after the widening
    directory = copy_migrations(tmp_path / "m")
    ids = [path for path in directory.glob("*.sql") if len(path.name.split("_", 1)[0]) != NUMBER_DIGITS]
    assert ids  # the series has migrations with an ID (20261210102738_wait_wake the first)
    for path in ids:
        path.unlink()
    assert migrate(runner_dsn, directory).status == "applied"
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        conn.execute("ALTER TABLE runner.schema_version ALTER COLUMN version TYPE integer")
    assert _version_type(runner_dsn) == "integer"
    assert migrate(runner_dsn) == MigrationResult("applied", count=len(ids))
    assert _version_type(runner_dsn) == "bigint"
    assert migrate(runner_dsn).status == "unchanged"


def test_unreachable_store() -> None:
    with pytest.raises(RunnerError) as caught:
        migrate("host=127.0.0.1 port=1 user=nobody dbname=none connect_timeout=1")
    assert (caught.value.code, caught.value.name) == ("store_unavailable", None)


def test_advisory_lock_timeout(runner_dsn: str) -> None:
    with psycopg.connect(runner_dsn, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK,))
        with pytest.raises(RunnerError) as caught:
            migrate(runner_dsn, lock_timeout_ms=100)
        assert caught.value.code == "migration_locked"
    assert migrate(runner_dsn).status == "applied"


def test_concurrent_migrations_serialise(runner_dsn: str) -> None:
    results: list[MigrationResult] = []
    threads = [threading.Thread(target=lambda: results.append(migrate(runner_dsn))) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(r.status for r in results) == ["applied", "unchanged", "unchanged"]


def test_lock_released_after_failure(runner_dsn: str, tmp_path: Path) -> None:
    directory = copy_migrations(tmp_path / "m")
    path = directory / "0001_runner.sql"
    assert migrate(runner_dsn, directory).status == "applied"
    path.write_text("-- changed\n", encoding="utf-8")
    with pytest.raises(RunnerError):
        migrate(runner_dsn, directory)
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        assert conn.execute("SELECT pg_try_advisory_lock(%s)", (ADVISORY_LOCK,)).fetchone() == (True,)


def test_module_dir() -> None:
    assert migrate_module.MIGRATIONS_DIR.name == "migrations"


# --- pool -------------------------------------------------------------------------------------------------------


def test_pool_opens_and_closes(runner_dsn: str) -> None:
    migrate(runner_dsn)

    async def scenario() -> object:
        pool = await open_pool(runner_dsn, min_size=1, max_size=2)
        try:
            async with pool.connection() as conn:
                row = await (await conn.execute("SELECT count(*) FROM runner.schema_version")).fetchone()
        finally:
            await pool.close()
        return row

    assert asyncio.run(scenario()) == (len(load_migrations()),)


def test_pool_unreachable() -> None:
    async def scenario() -> None:
        await open_pool("host=127.0.0.1 port=1 user=nobody dbname=none connect_timeout=1", timeout=0.5)

    with pytest.raises(RunnerError) as caught:
        asyncio.run(scenario())
    assert caught.value.code == "store_unavailable"


# --- cluster ----------------------------------------------------------------------------------------------------


def test_cluster_lifecycle_real(tmp_path: Path) -> None:
    """Real initdb/pg_ctl under a test home: create, migrate, stop, restart; identity survives a store wipe."""
    home = tmp_path / "home"
    write_keys(home, generate_keys())
    write_device(
        home,
        Device(
            device_id=uid(),
            kind="org",
            hub_url="https://hub.example.org",
            hub_key="A" * 43,
            enrolled_at="2026-11-21T12:00:00.000Z",
        ),
    )
    before = load_identity(home)
    pg_dir = home / "pg"
    try:
        dsn = start_store(pg_dir)
        assert f"dbname={DATABASE}" in dsn
        wanted = durable_wal_sync_method()
        with psycopg.connect(dsn) as conn:
            row = conn.execute("SHOW wal_sync_method").fetchone()
        assert row is not None
        assert wanted is None or row[0] == wanted
        assert (pg_dir / "port").is_file()
        conf = (pg_dir / "data" / "postgresql.conf").read_text(encoding="utf-8")
        assert "listen_addresses = '127.0.0.1'" in conf
        assert migrate(dsn).status == "applied"
        stop_store(pg_dir)
        stop_store(pg_dir)
        dsn_again = start_store(pg_dir)
        assert dsn_again == dsn
        assert migrate(dsn_again).status == "unchanged"
    finally:
        stop_store(pg_dir)
    shutil.rmtree(pg_dir)
    assert load_identity(home) == before
    try:
        dsn = start_store(pg_dir)
        assert migrate(dsn).status == "applied"
    finally:
        stop_store(pg_dir)
    assert load_identity(home) == before
    stop_store(tmp_path / "never-created")


def failing_ensure(_path: Path) -> str:
    raise PgError("server said: password=hunter2")


def failing_stop(_path: Path) -> None:
    raise OSError("disk")


def test_cluster_errors_hide_server_text(tmp_path: Path) -> None:
    with pytest.raises(RunnerError) as caught:
        start_store(tmp_path / "pg", ClusterTools(ensure=failing_ensure))
    assert (caught.value.code, str(caught.value)) == ("store_unavailable", "store_unavailable")
    with pytest.raises(RunnerError) as caught:
        stop_store(tmp_path / "pg", ClusterTools(stop=failing_stop, exists=lambda _p: True))
    assert caught.value.code == "store_unavailable"


def test_create_database_is_idempotent(runner_pg_admin: str) -> None:
    name = "t_run_" + uuid.uuid4().hex[:12]
    tools = ClusterTools(ensure=lambda _p: runner_pg_admin)
    try:
        first = tools.create_database(runner_pg_admin, name)
        assert tools.create_database(runner_pg_admin, name) == first
    finally:
        with psycopg.connect(runner_pg_admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))


def test_database_errors_after_connect_hide_their_text(runner_pg_admin: str, runner_dsn: str) -> None:
    """A role without CREATE on the database: the server error becomes `store_unavailable`, no text leaks."""
    role = "t_run_role_" + uuid.uuid4().hex[:8]
    with psycopg.connect(runner_pg_admin, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
    try:
        limited = psycopg.conninfo.make_conninfo(runner_dsn, user=role)
        with pytest.raises(RunnerError) as caught:
            migrate(limited)
        assert (caught.value.code, str(caught.value)) == ("store_unavailable", "store_unavailable")
    finally:
        with psycopg.connect(runner_pg_admin, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_create_database_errors_hide_their_text(tmp_path: Path) -> None:
    def refuse(_admin: str, _name: str) -> str:
        raise psycopg.errors.InsufficientPrivilege("permission denied for database secret_name")

    tools = ClusterTools(ensure=lambda _p: "host=127.0.0.1", create_database=refuse)
    with pytest.raises(RunnerError) as caught:
        start_store(tmp_path / "pg", tools)
    assert str(caught.value) == "store_unavailable"


def test_store_exists(tmp_path: Path) -> None:
    assert store_exists(tmp_path / "pg") is False
    (tmp_path / "pg" / "data").mkdir(parents=True)
    (tmp_path / "pg" / "data" / "PG_VERSION").write_text("16", encoding="utf-8")
    assert store_exists(tmp_path / "pg") is True

    def broken(_path: Path) -> bool:
        raise PgError("cannot inspect cluster under /private/path")

    with pytest.raises(RunnerError) as caught:
        store_exists(tmp_path / "pg", ClusterTools(exists=broken))
    assert str(caught.value) == "store_unavailable"


# --- durability (HOT-25) -------------------------------------------------------------------------------------------


def test_the_durable_wal_sync_method_of_each_system() -> None:
    """macOS needs `F_FULLFSYNC` (fsync_writethrough); elsewhere PostgreSQL's default reaches the medium."""
    assert durable_wal_sync_method("darwin") == DARWIN_WAL_SYNC_METHOD == "fsync_writethrough"
    assert durable_wal_sync_method("linux") is None
    assert device_tools().wal_sync_method == durable_wal_sync_method(sys.platform)
    assert ClusterTools().wal_sync_method is None  # a test's tools on a shared server change nothing
    assert Host().cluster == device_tools()


def _wal_sync_method(dsn: str) -> str:
    with psycopg.connect(dsn) as conn:
        row = conn.execute("SHOW wal_sync_method").fetchone()
    assert row is not None
    return str(row[0])


def test_every_start_checks_and_sets_the_wal_sync_method(tmp_path: Path) -> None:
    """A real cluster: the first start sets the value (ALTER SYSTEM and a reload, no restart: the port and every open
    connection stay), later starts only check it - so an existing installation gets it at its next start. `fsync`
    stands in for the macOS value: valid on every system and never PostgreSQL's default."""
    pg_dir = tmp_path / "pg"
    tools = ClusterTools(wal_sync_method="fsync")
    try:
        admin = pg.ensure_cluster(pg_dir)
        with psycopg.connect(admin) as open_before:
            dsn = start_store(pg_dir, tools)
            assert open_before.execute("SELECT 1").fetchone() == (1,)  # not restarted
        assert _wal_sync_method(dsn) == "fsync"
        auto = (pg_dir / "data" / "postgresql.auto.conf").read_text(encoding="utf-8")
        assert "wal_sync_method = 'fsync'" in auto
        assert start_store(pg_dir, tools) == dsn
        assert ensure_durable(admin, tools) == "ok"
        assert ensure_durable(admin, ClusterTools(wal_sync_method=None)) == "default"
        assert ensure_durable(admin, ClusterTools(wal_sync_method="open_sync")) == "set"
    finally:
        stop_store(pg_dir)


def test_the_daemons_cluster_gets_the_connections_its_pools_need(tmp_path: Path) -> None:
    """HOT-42: PostgreSQL's 100 connections of `initdb` capped the daemon's pools below what the host carries. The
    daemon's start raises `max_connections` once (a restart of its own cluster, before it opens its pools); later
    starts only check it. Tools of a shared server never change it."""
    pg_dir = tmp_path / "pg"
    tools = ClusterTools(own_server=True)
    try:
        dsn = start_store(pg_dir, tools, connections=150)
        with psycopg.connect(dsn) as conn:
            row = conn.execute("SHOW max_connections").fetchone()
        assert row == ("150",)
        assert "max_connections = '150'" in (pg_dir / "data" / "postgresql.auto.conf").read_text(encoding="utf-8")
        admin = pg.ensure_cluster(pg_dir)
        assert ensure_connections(admin, pg_dir, 150, tools) == "ok"
        assert ensure_connections(admin, pg_dir, 120, tools) == "ok"  # more than enough already: never lowered
        assert ensure_connections(admin, pg_dir, 999, ClusterTools()) == "default"
        assert start_store(pg_dir, tools, connections=150) == dsn
    finally:
        stop_store(pg_dir)
    assert device_tools().own_server is True
    assert ClusterTools().own_server is False


def test_the_daemons_cluster_bounds_the_files_of_each_backend(tmp_path: Path) -> None:
    """HOT-61: the cluster inherits the daemon's raised open-file limit; `max_files_per_process` bounds each backend
    (one restart at the first start, later starts only check it; tools of a shared server leave it alone)."""
    pg_dir = tmp_path / "pg"
    tools = ClusterTools(own_server=True)
    try:
        dsn = start_store(pg_dir, tools, connections=110)
        with psycopg.connect(dsn) as conn:
            row = conn.execute("SHOW max_files_per_process").fetchone()
        assert row == (str(FILES_PER_BACKEND),)
        admin = pg.ensure_cluster(pg_dir)
        assert ensure_files(admin, pg_dir, tools) == "ok"
        assert ensure_files(admin, pg_dir, ClusterTools()) == "default"
    finally:
        stop_store(pg_dir)


def test_a_cluster_an_older_daemon_left_running_is_restarted_once(tmp_path: Path) -> None:
    """HOT-61: PostgreSQL outlives the daemon that started it and keeps its limits; the next daemon stops it before
    `start_store` starts it as its own child. A stopped cluster, a missing one and a shared server stay as they are."""
    pg_dir = tmp_path / "pg"
    tools = ClusterTools(own_server=True)
    assert restart_inherited(pg_dir, tools) is False  # no cluster yet
    try:
        start_store(pg_dir, tools)
        assert restart_inherited(pg_dir, ClusterTools()) is False  # a shared server is never stopped
        assert pg.cluster_running(pg_dir) is True
        assert cluster_running(pg_dir) is True  # the daemon's probe answers like the legacy one on a real cluster
        assert restart_inherited(pg_dir, tools) is True
        assert pg.cluster_running(pg_dir) is False
        assert cluster_running(pg_dir) is False
        assert restart_inherited(pg_dir, tools) is False  # stopped already
    finally:
        stop_store(pg_dir)


def test_a_cluster_that_cannot_be_probed_is_store_unavailable(tmp_path: Path) -> None:
    def broken(_pg_dir: Path) -> bool:
        raise pg.PgError("pg_ctl is not installed")

    with pytest.raises(RunnerError) as caught:
        restart_inherited(tmp_path / "pg", ClusterTools(own_server=True, running=broken))
    assert caught.value.code == "store_unavailable"


def test_a_value_that_does_not_hold_is_store_not_durable(tmp_path: Path) -> None:
    """When the reload does not happen (here: a reload that does nothing), new backends still see the old value: the
    daemon refuses to start instead of running without durable commits."""
    pg_dir = tmp_path / "pg"
    admin = pg.ensure_cluster(pg_dir)
    try:
        tools = ClusterTools(
            ensure=lambda _p: admin, reload=lambda _admin: None, wal_sync_method="fsync", durable_wait_s=0.2
        )
        with pytest.raises(RunnerError) as caught:
            start_store(pg_dir, tools)
        assert caught.value.code == "store_not_durable"
    finally:
        pg.stop_cluster(pg_dir)


# --- authentication ---------------------------------------------------------------------------------------------


def _logs_in(pg_dir: Path, user: str = ROLE, password: str | None = None) -> bool:
    """Whether a login over 127.0.0.1 succeeds without the store's password file (with `password` when given)."""
    extra = {} if password is None else {"password": password}
    dsn = psycopg.conninfo.make_conninfo(
        host="127.0.0.1",
        port=(pg_dir / "port").read_text(encoding="utf-8"),
        user=user,
        dbname="postgres",
        connect_timeout=5,
        passfile=str(pg_dir / "absent"),
        **extra,
    )
    try:
        with psycopg.connect(dsn):
            return True
    except psycopg.OperationalError:
        return False


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_new_store_accepts_only_its_role_with_the_password(tmp_path: Path) -> None:
    """The device's own cluster is created with the password: no login over 127.0.0.1 without it or with another one,
    none of another role (even with that role's own password); the DSN names the password file, never the password,
    and no copy of the password stays beside it. A start of the existing cluster first gives a password file others may
    read 0600 again."""
    pg_dir = tmp_path / "pg"
    try:
        dsn = start_store(pg_dir)
        info = psycopg.conninfo.conninfo_to_dict(dsn)
        assert (info["passfile"], info["user"], info["dbname"]) == (str(pg_dir / PASSFILE), ROLE, DATABASE)
        assert info["password"] == ""
        assert (_mode(pg_dir), _mode(pg_dir / PASSFILE)) == (0o700, 0o600)
        assert (pg_dir / "data" / HBA_FILE).read_text(encoding="utf-8") == HBA
        assert store_auth(pg_dir, dsn) == AUTH_METHOD
        hidden = [entry.name for entry in (*pg_dir.iterdir(), *(pg_dir / "data").iterdir()) if entry.name[0] == "."]
        assert hidden == []
        with psycopg.connect(dsn, autocommit=True) as conn:
            row = conn.execute(
                "SELECT rolpassword LIKE 'SCRAM-SHA-256$%%' FROM pg_authid WHERE rolname = %s", (ROLE,)
            ).fetchone()
            conn.execute("CREATE ROLE other LOGIN PASSWORD 'other-password'")
        assert row == (True,)
        assert _logs_in(pg_dir) is False
        assert _logs_in(pg_dir, ROLE, "wrong") is False
        assert _logs_in(pg_dir, "other", "other-password") is False
        assert _logs_in(pg_dir, ROLE, store_password(pg_dir)) is True
        stop_store(pg_dir)
        assert start_store(pg_dir) == dsn
        assert _logs_in(pg_dir) is False
        # a password file others may read (libpq would ignore it) is 0600 again before the start's first login
        stop_store(pg_dir)
        (pg_dir / PASSFILE).chmod(0o644)
        assert start_store(pg_dir) == dsn
        assert (_mode(pg_dir / PASSFILE), store_auth(pg_dir, dsn)) == (0o600, AUTH_METHOD)
        # a lost password file is never replaced by a new password the role does not know
        (pg_dir / PASSFILE).unlink()
        with pytest.raises(PgError, match="password"):  # the server asks for the password the start no longer has
            ensure_device_cluster(pg_dir)
        with pytest.raises(PgError, match="missing"):
            store_password(pg_dir, create=False)
        with pytest.raises(RunnerError) as caught:
            start_store(pg_dir)
        assert caught.value.code == "store_unavailable"
        assert not (pg_dir / PASSFILE).exists()
        assert _logs_in(pg_dir) is False
    finally:
        stop_store(pg_dir)


def test_a_store_of_an_older_runner_needs_the_password_after_its_next_start(tmp_path: Path) -> None:
    """A cluster of an older runner (`agent_cli.pg` with `--auth=trust`: any login over 127.0.0.1) keeps its data and
    accepts only the role with its password after its next start - while it runs (a reload: an open connection stays),
    again after a start that ended between the password and the rule or found a rule file that is not text, and after
    a stop."""
    pg_dir = tmp_path / "pg"
    try:
        admin = pg.ensure_cluster(pg_dir)
        with psycopg.connect(pg.create_database(admin, DATABASE), autocommit=True) as conn:
            conn.execute("CREATE TABLE kept (value text)")
            conn.execute("INSERT INTO kept VALUES ('row')")
        assert (_logs_in(pg_dir), store_auth(pg_dir, admin)) == (True, "none")
        with psycopg.connect(admin) as open_before:
            dsn = start_store(pg_dir)
            assert open_before.execute("SELECT 1").fetchone() == (1,)  # reloaded, not restarted
        assert (_logs_in(pg_dir), store_auth(pg_dir, dsn)) == (False, AUTH_METHOD)
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT value FROM kept").fetchall() == [("row",)]
        (pg_dir / "data" / HBA_FILE).write_text("host all all 127.0.0.1/32 trust\n", encoding="utf-8")
        reload_config(dsn)
        assert (_logs_in(pg_dir), store_auth(pg_dir, dsn)) == (True, "none")
        assert start_store(pg_dir) == dsn
        assert (_logs_in(pg_dir), store_auth(pg_dir, dsn)) == (False, AUTH_METHOD)
        # a rule file that is not text (here a comment) is not the rule either
        (pg_dir / "data" / HBA_FILE).write_bytes(b"# \xff\nhost all all 127.0.0.1/32 trust\n")
        assert start_store(pg_dir) == dsn
        assert (pg_dir / "data" / HBA_FILE).read_text(encoding="utf-8") == HBA
        assert (_logs_in(pg_dir), store_auth(pg_dir, dsn)) == (False, AUTH_METHOD)
        stop_store(pg_dir)
        assert start_store(pg_dir) == dsn
        assert _logs_in(pg_dir) is False
    finally:
        stop_store(pg_dir)


def test_a_rule_the_server_does_not_load_fails_the_start_and_the_next_start_loads_it(tmp_path: Path) -> None:
    """When the server does not load the new rule (here: a reload that does nothing), the start fails instead of going
    on while the old rule still admits every login; the file already holds the new rule, so the next start decides by
    what the server admits and loads it (`doctor` then reports the store as it really is)."""
    pg_dir = tmp_path / "pg"
    admin = pg.ensure_cluster(pg_dir)
    try:
        with pytest.raises(PgError, match="did not load"):
            require_password(pg_dir, admin, store_password(pg_dir), reload=lambda _dsn: None, wait_s=0.2)
        # the rule file is the new one, the server still admits: `doctor` reports what the server admits
        assert (pg_dir / "data" / HBA_FILE).read_text(encoding="utf-8") == HBA
        assert (_logs_in(pg_dir), store_auth(pg_dir, admin)) == (True, "none")
        start_store(pg_dir)
        assert _logs_in(pg_dir) is False
    finally:
        pg.stop_cluster(pg_dir)


def test_a_failure_that_is_not_the_password_question_decides_nothing(tmp_path: Path) -> None:
    """Only the server's question for a password counts as refused: a server that does not answer (or has no free
    connection, or is starting) fails the check, and with it the start, instead of passing for a refusal."""
    pg_dir = tmp_path / "pg"
    pg_dir.mkdir(mode=0o700)
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    nowhere = f"host=127.0.0.1 port={port} user={ROLE} dbname=postgres"
    with pytest.raises(PgError):
        admits_without_password(pg_dir, nowhere)
    assert store_auth(pg_dir, nowhere) == "unknown"
    (pg_dir / "data").mkdir()
    (pg_dir / "data" / HBA_FILE).write_text(HBA, encoding="utf-8")
    with pytest.raises(PgError):
        require_password(pg_dir, nowhere, "0" * 64)


def test_a_password_in_the_environment_changes_no_login_to_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store's logins use its password file whatever `PGPASSWORD` holds: another value does not keep the store
    from starting, and the store's own value does not turn the question for a login without the password into a
    login."""
    pg_dir = tmp_path / "pg"
    monkeypatch.setenv("PGPASSWORD", "another-password")
    try:
        dsn = start_store(pg_dir)
        stop_store(pg_dir)
        assert start_store(pg_dir) == dsn
        monkeypatch.setenv("PGPASSWORD", store_password(pg_dir, create=False))
        assert admits_without_password(pg_dir, dsn) is False
        assert store_auth(pg_dir, dsn) == AUTH_METHOD
        assert start_store(pg_dir) == dsn
    finally:
        stop_store(pg_dir)


def test_a_start_waits_for_the_server_before_asking_it_about_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server that another process is still starting answers no login yet: the start waits until it answers
    (`agent_cli.pg.wait_ready`) before it asks whether the server admits the role without a password."""
    pg_dir = tmp_path / "pg"
    calls: list[str] = []
    wait_ready = pg.wait_ready
    probe = cluster_module.admits_without_password

    def ready(dsn: str, timeout: float = 10.0) -> None:
        calls.append("ready")
        wait_ready(dsn, timeout)

    def asked(where: Path, dsn: str) -> bool:
        calls.append("asked")
        return probe(where, dsn)

    monkeypatch.setattr(pg, "wait_ready", ready)
    monkeypatch.setattr(cluster_module, "admits_without_password", asked)
    try:
        ensure_device_cluster(pg_dir)
        assert calls[:2] == ["ready", "asked"]
    finally:
        stop_store(pg_dir)


def test_the_password_file_is_on_the_drive_before_it_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`store_password` hands out the password only after the file and its directory entry are written through:
    `fsync` of the directory and of the file, the file through the drive's cache (`F_FULLFSYNC`) where the system
    has it."""
    pg_dir = tmp_path / "pg"
    pg_dir.mkdir(mode=0o700)
    synced: list[int] = []
    full: list[tuple[int, int]] = []
    real_fsync = os.fsync

    def fsync(descriptor: int) -> None:
        synced.append(os.fstat(descriptor).st_ino)
        real_fsync(descriptor)

    def fcntl_call(descriptor: int, operation: int, *_rest: object) -> int:
        full.append((os.fstat(descriptor).st_ino, operation))
        return 0

    monkeypatch.setattr(os, "fsync", fsync)
    password = store_password(pg_dir)
    passfile = pg_dir / PASSFILE
    assert pg_dir.stat().st_ino in synced
    synced.clear()
    monkeypatch.setattr(fcntl, "F_FULLFSYNC", 51, raising=False)
    monkeypatch.setattr(fcntl, "fcntl", fcntl_call)
    assert store_password(pg_dir) == password
    assert synced == [pg_dir.stat().st_ino]
    assert full == [(passfile.stat().st_ino, 51)]
    monkeypatch.delattr(fcntl, "F_FULLFSYNC")
    synced.clear()
    assert store_password(pg_dir) == password
    assert synced == [pg_dir.stat().st_ino, passfile.stat().st_ino]


def test_the_password_file(tmp_path: Path) -> None:
    """Written once (0600, random, libpq's format; concurrent first starts read the same one) and read by every start;
    a file others may read gets 0600 again (libpq would ignore it); a malformed file or a symbolic link is refused and
    the start creates no cluster."""
    pg_dir = tmp_path / "pg"
    pg_dir.mkdir(mode=0o700)
    with ThreadPoolExecutor(max_workers=8) as workers:
        found = set(workers.map(lambda _n: store_password(pg_dir), range(8)))
    assert len(found) == 1
    password = found.pop()
    path = pg_dir / PASSFILE
    assert re.fullmatch("[0-9a-f]{64}", password)
    assert path.read_text(encoding="utf-8") == f"*:*:*:{ROLE}:{password}\n"
    assert [entry.name for entry in pg_dir.iterdir()] == [PASSFILE]
    path.chmod(0o644)
    assert store_password(pg_dir) == password
    assert _mode(path) == 0o600
    path.write_bytes(b"*:*:*:agent:\xff\n")  # not text
    with pytest.raises(PgError, match="malformed"):
        store_password(pg_dir)
    path.write_text(f"*:*:*:{ROLE}:short\n", encoding="utf-8")
    with pytest.raises(PgError, match="malformed"):
        store_password(pg_dir)
    with pytest.raises(RunnerError) as caught:
        start_store(pg_dir)
    assert caught.value.code == "store_unavailable"
    path.unlink()
    target = tmp_path / "elsewhere"
    target.write_text(f"*:*:*:{ROLE}:{'0' * 64}\n", encoding="utf-8")
    path.symlink_to(target)
    with pytest.raises(OSError, match="symbolic links"):  # O_NOFOLLOW: ELOOP
        store_password(pg_dir)
    with pytest.raises(RunnerError) as caught:
        start_store(pg_dir)
    assert caught.value.code == "store_unavailable"
    assert not (pg_dir / "data").exists()


def test_a_failing_initdb_leaves_no_cluster_and_no_copy_of_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = tmp_path / "bin"
    tools.mkdir()
    initdb = tools / "initdb"
    initdb.write_text("#!/bin/sh\necho 'initdb: cannot create the cluster' >&2\nexit 1\n", encoding="utf-8")
    initdb.chmod(0o755)
    monkeypatch.setenv("AGENT_PG_BIN", str(tools))
    pg_dir = tmp_path / "pg"
    with pytest.raises(PgError, match="initdb: cannot create the cluster"):
        ensure_device_cluster(pg_dir)
    assert [entry.name for entry in pg_dir.iterdir()] == [PASSFILE]
    with pytest.raises(RunnerError) as caught:
        start_store(pg_dir)
    assert caught.value.code == "store_unavailable"
