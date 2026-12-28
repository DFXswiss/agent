"""Column check of the hub database against the exhaustive list of what the hub sees (04-crypto.md section 7, E2E-09).

Every column of schema `hub` has one entry below: the row of 04-crypto.md section 7 it belongs to (`CATEGORIES`) and
its content type (`CONTENT`). The check compares the live schema with this map - a column without an entry, an entry
without a column, or a column whose SQL type does not fit its content type is a deviation - and checks the values of
every text-like column: identifiers, states, kinds, codes, hashes and signed JSON documents (strings and object keys)
consist of tokens only (`TOKEN`: no white space, nothing outside ASCII). That rules out free text with spaces or
non-ASCII letters in a column the map calls metadata; a single ASCII word would pass, which is why the canary scan
(`plaintext_scan.py`, whose canaries include a single-word ASCII one per field) is the check for content itself.
Confidential content is only allowed as ciphertext (`ciphertext` category: sealed under keys the hub never holds,
04-crypto.md section 4). Columns that section 7 does not name literally are listed in ADR-046 with their reasons.

`report(columns, bad)` builds the report from the live columns (`COLUMNS_SQL`) and the result of `values_sql(...)`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

# The rows of 04-crypto.md section 7 ("What the hub sees in plaintext (exhaustive)") plus encrypted content.
CATEGORIES: dict[str, str] = {
    "ids": "IDs of orgs, workgroups, tasks, sessions, operations, devices, users, events, whiteboard entries",
    "logs": "Membership and platform logs (roles, accesses, public keys, invite IDs, device assignments, epochs)",
    "auth": "Passkey credential IDs and public keys, sign counters, session public keys",
    "events": "Event headers (kind, scope, epoch, author, task, session, ref, ts, lh), sizes, receive times",
    "tasks": "Task state, owner, timestamps; session state, device, VM ID, parent session, depth, model access kind, "
    "model ID; the GitHub identity (record ID) chosen for a task or session",
    "operations": "Operation type, state, decision, error code, dedupe tag, timestamps, actor; the GitHub identity "
    "(record ID) an operation acted with and the human who triggered it",
    "metrics": "Resource metrics, token counters, cost, context-window percentage, subscription quota percentages; "
    "anonymous UI health counters per day, web client version and view type (ADR-086)",
    "notifications": "Notification records (recipient, kind, target IDs)",
    "attention": "Attention record of a task (category, reason code, ref ID, times, subagent counters), derived from "
    "the task, session and operation metadata (ADR-076)",
    "audit": "Audit and read-log rows (actor, action, target IDs, result)",
    "credentials": "Credential metadata (owner, owner kind user/org, kind, version, epoch, times, primary mark); "
    "default GitHub identities (record ID) of organizations and workgroups; the App ID and slug of a company record "
    "that holds a GitHub App (ADR-681); the use mirror of a shared Claude "
    "subscription (organizations, operator pool; ADR-090); the numeric ID of a user's Telegram bot with its state "
    "code, report time, reporting device and two counters (ADR-706)",
    "settings": "User settings (model access preference, model choice, locale, fallback of the model access)",
    "community": "Community metadata (14-community.md section 2.3, ADR-069): message IDs, authors, sequence numbers, "
    "times, sizes, tombstones, key epochs and checks, key requests, members, read positions, mutes, moderators",
    "mainagents": "Main agents (ADR-095): the task's number in its organization, a child session's place below its "
    "main agent, the ID of the newest task.agent_name event, and in audit rows the agent as actor and the person it "
    "acted for - counters and IDs",
    "ciphertext": "Encrypted content (ADR-003): sealed under scope, credential or recipient keys the hub never holds",
    "agents": "Agents of a user (11-agent-access.md section 2): agent ID, public keys, state, times, claim hash, the "
    "source address of an open pairing, which login confirmed which pairing, which actions were taken by an agent, "
    "the mode of a pairing and its nonce (ADR-067)",
    "internal": "Hub bookkeeping without user data (applied schema migrations)",
    "placement": "Device placement pause (ADR-075 addendum 11): since when a platform operator closed a device "
    "for new sessions, which operator, and the reason the operator wrote; or for which release request the platform "
    "closed it (addendum 12); the canary task of a release request, its device, the commits before and after it and "
    "how it ended (ADR-1821 section 13)",
    "billing": "Usage charges and prepaid credit (ADR-062, AUD-04 A4): amounts, token and runtime quantities, model, "
    "access origin and VM size of each charge, balances, credit history, the price list versions, the USD/CHF rates "
    "and the CHF equivalent of each booking (books); per-device DFX keys (ADR-081): request, key reference, issuer, "
    "booked provider spend and the cost reported per session for the next booking",
    "shared": "Shared sessions (ADR-083): which person triggered an operation, a session and a consumption item, the "
    "daily consumption sum per person, which prompt came through the author's agent, withdrawal requests of prompts",
    "support": "Support (ADR-096): which users hold the role support and the display names the operator set for "
    "them, which workgroups are released to support with which access since when, the first access of a person per "
    "release",
    "contexts": "Context checkpoints (ADR-072): IDs, epoch, chunk counts, sizes, digest and chunk hashes, the signed "
    "manifest, times; pull-request links: opaque tag, epoch, task and session or the user who linked it, the sealed "
    "body of fixed length (ADR-084); restore outcomes",
    "attachments": "Attachments of prompts (ADR-109): object, workgroup, organization and uploading user IDs, chunk "
    "count, sizes, chunk hashes and the digest, upload and commit times",
    "profiles": "Rights profiles (ADR-094): names of own profiles, the operation types they allow, their read reach, "
    "who changed them and when; the profile snapshot of a task or a child session",
    "modes": "Working modes (ADR-098): the names and catalogue versions of the modes of a task, on or off, who chose "
    "them, how (web, tool, sentence, inherited), the operation and the originating task, who changed them when and "
    "why; the driver state (step name, counters, times); the settings only sealed",
    "watchers": "Watchers and mentions of a task (ADR-906 section 9): who watches which task since when and why "
    "(by choice, as creator, assignee or mentioned person), who ended a watch when; who was named as mentioned in "
    "which event of which task by whom and when; a person's notification preferences per kind (switches)",
    "worklogs": "Time logging and estimates of a task (ADR-906 section 9): who logged how many seconds of whose work "
    "on which task from when, who voided or replaced a log when; a task's original and remaining estimate in seconds",
    "sprints": "Sprints of a board (ADR-906 section 4): the board, number, state and UTC days of a sprint, who "
    "created, started, completed and archived it when; the sprint a task is in and its story points",
    "dates": "Start and due dates of a task (ADR-906 section 5): the two calendar days of a task, and on which UTC day "
    "the due day of which task was reached (the record of the due-day job)",
}

# Content type → SQL types it may have.
CONTENT: dict[str, frozenset[str]] = {
    "uuid": frozenset({"uuid"}),
    "time": frozenset({"timestamp with time zone", "date"}),
    # `numeric`: the exact sums of `metric_rollup_2h`; `double precision`: the averages of `device_capacity_step`
    "number": frozenset({"integer", "bigint", "smallint", "real", "numeric", "double precision"}),
    "flag": frozenset({"boolean"}),
    "bytes": frozenset({"bytea"}),  # public keys, signatures, hashes, challenges, ciphertext
    "code": frozenset({"text"}),  # one token: an ID, a kind, a state, a code, a hash, a version
    "codes": frozenset({"ARRAY"}),
    # a list of UUIDs (`uuid[]`): no text to check, like `uuid` (`codes` would compare a uuid with the token pattern)
    "uuids": frozenset({"ARRAY"}),
    # lists of times and of numbers (`timestamptz[]`, `float8[]`: the figures of `subscription_newest`): no text either
    "times": frozenset({"ARRAY"}),
    "numbers": frozenset({"ARRAY"}),
    # a list of flags (`boolean[]`: whether the samples of a packed row of steps read their token file)
    "flags": frozenset({"ARRAY"}),
    "json": frozenset({"jsonb", "text"}),  # a JSON document whose strings are tokens (signed entries, headers)
    "lines": frozenset({"text"}),  # lines of tokens (a signed statement)
    # written by the operator on the hub device, never by a user: a price list, the reason of a credit (ADR-062); the
    # reason a platform operator gave for closing a device for new sessions
    "operator": frozenset({"text", "jsonb"}),
    # a device's hardware name its runner proposes (model and chip, maker and model, else the host name; 04-crypto.md
    # section 7): words with spaces, never a label (labels are sealed in `device.profile`)
    "hardware": frozenset({"text"}),
    # the host name of a platform device (its first label, ADR-3033; 04-crypto.md section 7): one word that may hold
    # letters outside ASCII, never a label (labels are sealed in `device.profile`); never stored for an org device
    "host": frozenset({"text"}),
    # the name of an ignored entry of a core repository's lists - a test run or an endpoint -, in the clear so that a
    # page shows who repairs it (ADR-2778; 04-crypto.md section 7): words with spaces
    "entry": frozenset({"text"}),
}
CHECKED = ("code", "codes", "json", "lines")
TOKEN = r"^[A-Za-z0-9_.:/+=-]*$"

# table: default category | column:content[@category] ...
_MAP = """
audit: audit | seq:number at:time actor_id:uuid actor_kind:code action:code result:code org_id:uuid wg_id:uuid
  task_id:uuid session_id:uuid device_id:uuid target_kind:code target_id:code detail:json event_id:uuid prev_hash:code
  hash:code agent_id:uuid@agents on_behalf_of:uuid@mainagents
agent: agents | id:uuid user_id:uuid kem_pub:bytes sig_pub:bytes state:code bundle_ct:bytes@ciphertext
  label_ct:bytes@ciphertext claim_hash:bytes claim_misses:number source:code source_net:code created_at:time
  expires_at:time confirmed_at:time claimed_at:time last_used_at:time revoked_at:time replaces:uuid
  remote:flag nonce:bytes handover_ct:bytes@ciphertext own_identity:flag held_identity:flag gen:number cert:bytes
  user_ct:bytes@ciphertext session_id:uuid revoked_reason:code device_id:uuid device_sig:bytes handover_sig:bytes
audit_checkpoint: audit | hub_key_id:code seq:number hash:code published_at:time signature:bytes
audit_anchor: audit | seq:number hash:code kept:number kept_digest:code removed:number removed_first:number
  removed_last:number session_reads_before:time device_reads_before:time hub_key_id:code published_at:time
  signature:bytes
audit_verify: audit | id:number seq:number hash:code broken_seq:number checked_at:time sweep_started_at:time
  sweep_seq:number sweep_hash:code sweep_broken_seq:number swept_started_at:time swept_seq:number
browser_session: auth | key_id:code user_id:uuid@ids credential_id:bytes public_key:bytes statement:lines
  created_at:time expires_at:time ended_at:time pairing_id:uuid@agents
central_certificate: logs | device_id:uuid seq:number sig:bytes created_at:time
release_canary: placement | task_id:uuid@ids release_id:uuid@ids org_id:uuid@ids wg_id:uuid@ids person_id:uuid@ids
  state:code reason:code device_id:uuid commit_sha:code bound_at:time base_sha:code head_sha:code seen_sha:code
  seen_parents:codes seen_signature:code read_at:time read_error:code error_at:time stopped_at:time created_at:time
  updated_at:time
release_review_run: operations | task_id:uuid@ids org_id:uuid@ids wg_id:uuid@ids repo_id:uuid number:number type:code
  base:code base_sha:code head_sha:code from_sha:code builds_on:uuid person_id:uuid@ids state:code reason:code
  findings:number record_id:uuid closing:flag created_at:time updated_at:time posted_at:time
release_update: placement | release_id:uuid@ids device_id:uuid org_id:uuid@ids wg_id:uuid@ids commit_sha:code
  state:code reason:code exit_status:number runner_sha:code ordered_at:time updated_at:time
renewal_handover: credentials | id:uuid device_id:uuid executor_id:uuid executor_seq:number subscription_id:uuid
  owner_id:uuid base_version:number sealed:bytes@ciphertext sig:bytes created_at:time confirmed_at:time
  confirmed_by:uuid outcome:code
minted_handover: credentials | id:uuid device_id:uuid executor_id:uuid executor_seq:number owner_id:uuid ref:code
  sealed:bytes@ciphertext sig:bytes created_at:time confirmed_at:time confirmed_by:uuid outcome:code
central_route: operations | id:number operation_id:uuid session_id:uuid device_id:uuid type:code executor_id:uuid
  executor_seq:number routed_at:time
central_transfer: operations | id:number operation_id:uuid session_id:uuid step:code kind:code device_id:uuid
  executor_id:uuid boot_key:bytes boot_sig:bytes at:time
central_channel: operations | id:number executor_id:uuid url:code reported_at:time
ceremony: auth | id:uuid kind:code challenge:bytes user_id:uuid@ids invite_id:code@logs hub_value:bytes
  created_at:time expires_at:time used_at:time pairing_id:uuid@agents
community_epoch: community | epoch:number key_check:bytes created_by:uuid created_at:time
community_member: community | user_id:uuid joined_at:time last_read_seq:number muted_at:time muted_by:uuid
community_message: community | seq:number id:uuid author_id:uuid epoch:number created_at:time ct_bytes:number
  header:json ct:bytes@ciphertext sig:bytes deleted_at:time deleted_as:code deleted_by:uuid
community_moderator: community | user_id:uuid granted_at:time
community_reject: community | wrapper_id:uuid user_id:uuid rejected_at:time
community_request: community | user_id:uuid id:uuid kem_pub:bytes sig:bytes created_at:time offered_at:time
  epoch:number wrap:bytes@ciphertext wrapped_by:uuid wrap_sig:bytes wrapped_at:time
community_wrap: community | epoch:number user_id:uuid wrap:bytes@ciphertext sig:bytes created_at:time
attachment_chunk: attachments | object_id:uuid chunk_index:number ct:bytes@ciphertext sha256:bytes
attachment_object: attachments | id:uuid@ids org_id:uuid@ids wg_id:uuid@ids author_id:uuid@ids state:code
  chunks:number size:number digest:code created_at:time updated_at:time completed_at:time
context_chunk: contexts | object_id:uuid chunk_index:number ct:bytes@ciphertext sha256:bytes
context_object: contexts | id:uuid@ids org_id:uuid@ids wg_id:uuid@ids task_id:uuid@ids session_id:uuid@ids
  author_id:uuid@ids state:code chunks:number size:number epoch:number digest:code manifest_text:json sig:bytes
  created_at:time updated_at:time completed_at:time kind:code
credential: credentials | id:uuid owner_id:uuid kind:code version:number epoch:number header_text:json
  ct:bytes@ciphertext sig:bytes updated_at:time owner_kind:code created_at:time is_primary:flag
credential_notice: credentials | device_id:uuid owner_id:uuid kind:code changed_at:time
central_credential: credentials | id:uuid owner_id:uuid kind:code version:number header_text:json
  ct:bytes@ciphertext sig:bytes recipients:codes created_at:time updated_at:time removed_at:time
dedupe_slot: operations | wg_id:uuid epoch:number tag:code operation_id:uuid expires_at:time
entry_repair: operations | org_id:uuid repo_id:uuid list:code entry:entry task_id:uuid number:number
  asking_task_id:uuid operation_id:uuid assigned_at:time
pull_note: operations | id:uuid org_id:uuid wg_id:uuid repo_id:uuid pull_id:uuid number:number class:code head_sha:code
  session_id:uuid task_id:uuid at:time told_task_id:uuid delivered_at:time delivered_by:uuid delivered_session:uuid
device: logs | id:uuid@ids kind:code kem_pub:bytes sig_pub:bytes owner_org:uuid state:code enrolled_at:time
  certified_seq:number agent_version:code@metrics os:code@metrics arch:code@metrics capacity:json@metrics
  updated_at:time features:codes@metrics offline_since:time@metrics name_hint:hardware@metrics
  placement_paused_at:time@placement placement_paused_by:uuid@placement placement_pause_reason:operator@placement
  load_score:number@metrics load_measured_at:time@metrics placement_paused_release:code@placement
  runner_commit:code@metrics host_name:host@metrics
device_enrollment: logs | invite_id:code device_id:uuid request:json created_at:time certified_at:time
device_load: metrics | device_id:uuid measured_at:time cpu_use_pct:number memory_use_pct:number score:number
device_presence: metrics | device_id:uuid hub_instance:code connected_at:time last_heartbeat_at:time
  inbox_drained:uuids disconnected_at:time
device_request: operations | id:uuid user_id:uuid device_id:uuid kind:code state:code envelope:json@ciphertext
  created_at:time expires_at:time org_id:uuid slot:uuid
device_response: operations | request_id:uuid seq:number envelope:json@ciphertext created_at:time
device_stream: events | device_id:uuid last_origin_seq:number
event: events | scope_id:uuid scope_seq:number id:uuid scope:code org_id:uuid wg_id:uuid task_id:uuid
  session_id:uuid author_id:uuid author_kind:code kind:code ref:code epoch:number ts:time lh:number header_text:json
  ct:bytes@ciphertext sig:bytes size:number origin_device_id:uuid origin_seq:number received_at:time
event_audit_cover: audit | scope_id:uuid covered_seq:number
event_pruned: events | scope_id:uuid events:number seq_xor:number bytes:number updated_at:time
agent_profile: profiles | scope:code scope_id:uuid org_id:uuid name:code operations:codes reads:code updated_by:uuid
  updated_at:time
github_default: credentials | scope:code scope_id:uuid identity_id:uuid set_by:uuid set_at:time
github_enablement: credentials | identity_id:uuid wg_id:uuid set_by:uuid set_at:time
github_app: credentials | identity_id:uuid app_id:number slug:code set_by:uuid set_at:time
hosted_orchestrator: agents | user_id:uuid task_id:uuid created_at:time
hosted_orchestrator_task: agents | task_id:uuid user_id:uuid created_at:time number:number
identity_bundle: ciphertext | user_id:uuid@ids slot:code@auth ct:bytes updated_at:time@auth
invite: logs | id:code scope:code kind:code org_id:uuid log_seq:number created_by:uuid created_at:time
  expires_at:time registered_user:uuid registered_at:time used_at:time used_by:uuid revoked_at:time
  package_ct:bytes@ciphertext pk_inv:bytes
key_wrap: logs | scope:code scope_id:uuid epoch:number recipient_id:uuid wrap:bytes@ciphertext wrapped_by:uuid
  sig:bytes created_at:time
membership_entry: logs | org_id:uuid seq:number entry_text:json entry_hash:code type:code by_id:uuid
  subject_id:uuid received_at:time
metric_rollup: metrics | entity_kind:code entity_id:code ts:time device_id:uuid samples:number cpu_ratio_avg:number
  cpu_ratio_max:number mem_used_bytes_avg:number mem_used_bytes_max:number mem_limit_bytes_avg:number
  mem_limit_bytes_max:number disk_used_bytes_avg:number disk_used_bytes_max:number disk_limit_bytes_avg:number
  disk_limit_bytes_max:number free_vm_slots_avg:number free_vm_slots_max:number free_mem_bytes_avg:number
  free_mem_bytes_max:number net_rx_bytes:number net_tx_bytes:number uptime_seconds:number reachable:flag state:code
  cpu_busy_ratio_avg:number cpu_busy_ratio_max:number cpu_job_busy_ratio_avg:number cpu_job_busy_ratio_max:number
  cpu_psi_some_avg10_avg:number cpu_psi_some_avg10_max:number load1_avg:number load1_max:number
  cpu_psi_some_total_usec:number guest_mem_total_bytes_avg:number guest_mem_total_bytes_max:number
  guest_mem_available_bytes_avg:number guest_mem_available_bytes_max:number swap_total_bytes_avg:number
  swap_total_bytes_max:number mem_psi_some_avg10_avg:number mem_psi_some_avg10_max:number
  mem_psi_full_avg10_avg:number mem_psi_full_avg10_max:number mem_psi_some_avg60_avg:number
  mem_psi_some_avg60_max:number mem_psi_full_avg60_avg:number mem_psi_full_avg60_max:number oom_kills:number
metric_rollup_2h: metrics | entity_kind:code entity_id:code ts:time device_id:uuid samples:number cpu_samples:number
  cpu_sum:number mem_used_samples:number mem_used_sum:number mem_limit_samples:number mem_limit_sum:number
  cpu_seconds:number cpu_core_seconds:number
metric_rollup_cursor: metrics | id:number received_through:time folded_through:time coarse_before:time
  steps_before:time usage_before:time hours_before:time
device_capacity_step: metrics | device_id:uuid step:number ts:time cpu_ratio:number mem_used_bytes:number
  mem_limit_bytes:number
fleet_device_step: metrics | device_id:uuid step:number ts:time measurements:number figures:number
  cpu_use_sum:number memory_use_sum:number disk_use_milli_sum:number use_milli_sum:number cores:number
fleet_platform_step: metrics | step:number ts:time devices:number measured:number cores:number
  use_core_milli:number core_seconds:number
fleet_step_cursor: metrics | id:number computed_through:time backfill_before:time backfill_done:flag
  received_through:time redo_before:time
fleet_work_mark: metrics | ts:time marks:number done:number
runner_usage_entity: metrics | entity_kind:code entity_id:code session_id:uuid owner_id:uuid wg_id:uuid first_at:time
  last_at:time
runner_usage_last: metrics | wg_id:uuid day:time owner_id:uuid entity_kind:code entities:number
runner_usage_day: metrics | wg_id:uuid day:time owner_id:uuid entity_kind:code core_seconds:number cpu_seconds:number
runner_usage_2h: metrics | wg_id:uuid ts:time owner_id:uuid entity_kind:code core_seconds:number cpu_seconds:number
runner_usage_hour: metrics | wg_id:uuid ts:time owner_id:uuid kind:code core_seconds:number
runner_usage_hour_kind: metrics | wg_id:uuid ts:time kind:code core_seconds:number
runner_usage_person_hour: metrics | wg_id:uuid ts:time owner_id:uuid core_seconds:number
runner_usage_person_day: metrics | wg_id:uuid day:time owner_id:uuid core_seconds:number
ci_vm: metrics | vm_id:code session_id:uuid recorded_at:time
metric_total: metrics | entity_kind:code entity_id:code session_id:uuid task_id:uuid samples:number
  measured_seconds:number cpu_seconds:number cpu_core_seconds:number cpu_peak:number mem_seconds:number
  mem_byte_seconds:number mem_peak_bytes:number first_at:time last_at:time net_tx_last:number
metric_sample: metrics | entity_kind:code entity_id:code ts:time device_id:uuid cpu_ratio:number
  mem_used_bytes:number mem_limit_bytes:number disk_used_bytes:number disk_limit_bytes:number net_rx_bytes:number
  net_tx_bytes:number uptime_seconds:number reachable:flag state:code free_vm_slots:number free_mem_bytes:number
  received_at:time session_id:uuid cpus:number guest_mem_total_bytes:number guest_mem_available_bytes:number
  mem_reserve_bytes:number swap_total_bytes:number mem_psi_some_avg10:number mem_psi_some_avg60:number
  mem_psi_full_avg10:number mem_psi_full_avg60:number oom_kills:number mem_state:code mem_alarms:code
  cpu_busy_ratio:number cpu_job_busy_ratio:number cpu_psi_some_avg10:number cpu_psi_some_total_usec:number
  load1:number cpu_probe:code
job_memory: metrics | device_id:uuid job_id:code run_id:code workvm_id:code session_id:uuid started_at:time
  ended_at:time interval_ms:number step_ms:number peak_bytes:number oom_kills:number samples:json received_at:time
  disk:json
notification: notifications | id:uuid recipient_id:uuid kind:code org_id:uuid wg_id:uuid task_id:uuid ref:code
  created_at:time read_at:time
operation: operations | id:uuid org_id:uuid wg_id:uuid task_id:uuid session_id:uuid device_id:uuid actor_id:uuid
  type:code state:code error_code:code retryable:flag dedupe_epoch:number dedupe_tag:code duplicate_of:uuid
  attempt:number params_event_id:uuid result_event_id:uuid created_at:time decided_at:time started_at:time
  finished_at:time github_identity:uuid triggered_by:uuid executor_id:uuid boot_key:bytes boot_sig:bytes
operation_transition: operations | operation_id:uuid seq:number state:code error_code:code at:time by_id:uuid
org: logs | id:uuid@ids private:flag platform_access:flag default_wg:uuid created_by:uuid created_at:time
  log_head_seq:number log_head_hash:code rotation_pending:json platform_access_grant:flag
org_device: logs | org_id:uuid device_id:uuid assigned_seq:number unassigned_seq:number
org_member: logs | org_id:uuid principal_id:uuid kind:code role:code joined_seq:number removed_seq:number
  consented:flag
org_member_span: logs | org_id:uuid principal_id:uuid kind:code joined_seq:number removed_seq:number
org_member_span_fill: logs | id:number after_org:uuid done:flag pending:uuids
outbox_receipt: events | device_id:uuid origin_seq:number item_kind:code item_sha256:bytes status:code error:code
  received_at:time
passkey: auth | credential_id:bytes user_id:uuid@ids public_key:bytes sign_count:number transports:codes
  prf_seen:flag created_at:time last_used_at:time removed_at:time
platform_entry: logs | seq:number entry_text:json entry_hash:code type:code subject_id:uuid received_at:time
platform_policy: logs | name:code on:flag seq:number
platform_role: logs | user_id:uuid role:code granted_seq:number revoked_seq:number
support_access: support | wg_id:uuid user_id:uuid granted_seq:number first_at:time
support_access_due: support | id:uuid org_id:uuid user_id:uuid wg_ids:uuids at:time
support_person: support | user_id:uuid active:flag name:operator changed_at:time
support_release: support | wg_id:uuid org_id:uuid access:code granted_seq:number granted_at:time
pr_link: contexts | wg_id:uuid@ids epoch:number tag:code task_id:uuid@ids session_id:uuid@ids created_at:time
  sealed:code@ciphertext linked_by:uuid@ids outcome:code outcome_at:time outcome_seen_at:time assignee_id:uuid@ids
pr_link_watch: contexts | wg_id:uuid@ids epoch:number tag:code state:code conflict_key:code checked_at:time
  polled_at:time conflict_since:time told_key:code told_at:time told_session_id:uuid@ids conflict_at:time reason:code
  text_codes:code text_at:time
pr_link_notice: contexts | wg_id:uuid@ids epoch:number tag:code task_id:uuid@ids conflict_key:code
  sealed:code@ciphertext created_at:time
pr_involvement: contexts | id:uuid@ids wg_id:uuid@ids epoch:number tag:code task_id:uuid@ids session_id:uuid@ids
  user_id:uuid@ids role:code sealed:code@ciphertext at:time created_at:time
principal: ids | id:uuid kind:code created_at:time disabled_at:time
quota_snapshot: metrics | owner_id:uuid window:code used_percent:number resets_at:time severity:code
  fetched_at:time device_id:uuid
subscription_quota: metrics | credential_id:uuid owner_id:uuid windows:json unreadable:flag fetched_at:time
  device_id:uuid
subscription_limit: metrics | credential_id:uuid owner_id:uuid at:time until:time readable:flag device_id:uuid
  fetched_at:time
subscription_adoption: metrics | id:number at:time
subscription_own_use: credentials | credential_id:uuid owner_id:uuid kind:code since:time
subscription_use: credentials | credential_id:uuid owner_id:uuid pool:flag orgs:json set_at:time
subscription_account: credentials | credential_id:uuid owner_id:uuid account_ref:code seen_at:time source:code
subscription_need: metrics | credential_id:uuid owner_id:uuid cause:code blocker:code since:time fetched_at:time
  device_id:uuid
mailbox_use: credentials | credential_id:uuid owner_id:uuid wgs:json set_at:time
personal_rules_use: credentials | credential_id:uuid owner_id:uuid wg_id:uuid set_at:time
telegram_bot_use: credentials | id:uuid credential_id:uuid owner_id:uuid bot_id:number state:code refused:number
  blocked:number state_at:time device_id:uuid claimed:flag removed_at:time
quota_unreadable: metrics | owner_id:uuid since:time device_id:uuid
quota_limit: metrics | owner_id:uuid at:time until:time readable:flag device_id:uuid fetched_at:time
operator_quota: metrics | device_id:uuid at:time snapshot:json received_at:time
subscription_sample: metrics | credential_id:uuid owner_id:uuid bucket:time at:time reading:json state:json
  fable_state:json
operator_sample: metrics | device_id:uuid label:operator bucket:time at:time entry:json
subscription_step: metrics | credential_id:uuid step:number ts:time owner_id:uuid at:time general:number fable:number
operator_step: metrics | device_id:uuid label:operator step:number ts:time at:time read:flag general:number
  fable:number
subscription_step_gap: metrics | credential_id:uuid bucket:time
operator_step_gap: metrics | device_id:uuid label:operator bucket:time
subscription_step_fill: metrics | id:number record_id:uuid record_bucket:time records_done:flag device_id:uuid
  label:operator file_bucket:time file_read:time done:flag newest_record:uuid newest_owner:uuid
  newest_records_done:flag newest_device:uuid newest_label:operator newest_done:flag
subscription_newest: metrics | credential_id:uuid owner_id:uuid at:time starts:times general:numbers fable:numbers
operator_newest: metrics | device_id:uuid label:operator read:flag at:time starts:times general:numbers
  fable:numbers
subscription_course: metrics | credential_id:uuid step:number owner_id:uuid since:time at:times general:numbers
  fable:numbers
operator_course: metrics | device_id:uuid label:operator step:number since:time at:times read:flags general:numbers
  fable:numbers
dfx_issuer: billing | device_id:uuid announced_at:time
dfx_key: billing | request_id:uuid org_id:uuid device_id:uuid requested_at:time issuer_device_id:uuid key_ref:code
  envelope:code@ciphertext issued_at:time booked_micro_usd:number booked_at:time revoked_at:time closed_at:time
dfx_key_cost: billing | device_id:uuid session_id:uuid org_id:uuid cost_micro_usd:number
request_nonce: auth | key_id:code nonce:code seen_at:time
schema_version: internal | version:number name:code checksum:code applied_at:time
scope_epoch: logs | scope:code scope_id:uuid epoch:number created_at:time created_seq:number
scope_head: events | scope_id:uuid scope:code seq:number
session: tasks | id:uuid task_id:uuid org_id:uuid wg_id:uuid owner_id:uuid device_id:uuid vm_id:code
  parent_session_id:uuid origin_operation_id:uuid depth:number state:code state_reason:code model_access:code
  model_id:code agent_kind:code agent_version:code estimate_ms:number created_at:time ready_at:time
  first_working_at:time ended_at:time context_restore:code@contexts context_reason:code@contexts not_before:time
  github_identity:uuid wait_until:time dfx_choice:flag wait_at:time triggered_by:uuid@shared
  interrupted_at:time interruption_ended_at:time failover_of:uuid redeliver_event_id:uuid restore_object:uuid@contexts
  orchestrator_at:time
  agent_profile:json@profiles
  agent_path:code@mainagents
  local_session:flag
  recovery_of:uuid recovery_cause:code recovery_attempt:number placed_at:time
  local_seen_at:time local_control:code draft_missing_since:time@contexts
  release_requested_at:time release_closed_at:time release_target:uuid release_cut:flag
  release_event_id:uuid release_outcome:code release_need_mib:number@metrics moved_from:uuid
  requested_model:code subagent_setting_model:code
session_ping: notifications | id:uuid session_id:uuid kind:code level:code ref:code created_at:time
  delivered_at:time
session_transition: tasks | session_id:uuid seq:number state:code reason:code at:time received_at:time
  reported_by:uuid ready_since:time
session_release: tasks | session_id:uuid seq:number kind:code at:time requested_at:time target:uuid cut:flag
  event_id:uuid need_mib:number@metrics outcome:code closed_at:time
session_access: tasks | session_id:uuid seq:number kind:code source:code key:code wait:json cause:json applied:flag
  decided_at:time placed_at:time
access_decision: tasks | id:uuid session_id:uuid seq:number org_id:uuid device_id:uuid trigger:code kind:code
  source:code chosen:code wait:json reason:code candidates:json applied:flag decided_at:time
access_observation: tasks | id:uuid session_id:uuid seq:number org_id:uuid device_id:uuid access_key:code
  status:code model:code effect:code at:time received_at:time
access_limit: tasks | id:uuid access_key:code kind:code model:code identity:code at:time until:time ended_at:time
  org_id:uuid session_id:uuid device_id:uuid created_at:time reason:code ended_by:code
task: tasks | id:uuid org_id:uuid wg_id:uuid owner_id:uuid state:code state_reason:code created_at:time
  state_at:time last_activity_at:time closed_at:time placement_device_id:uuid placement_vm_id:code
  github_identity:uuid model_consent:flag agent_profile:json@profiles analysis:json
  number:number@mainagents status:code urgency:code assignee_id:uuid topic_id:uuid request_operation_id:uuid
  completed_by:code moved_at:time move_after_turn:time estimate_seconds:number@worklogs
  remaining_seconds:number@worklogs start_date:time@dates due_date:time@dates sprint_id:uuid@sprints
  points:number@sprints spent_seconds:number@worklogs
task_link: tasks | id:uuid org_id:uuid from_task_id:uuid to_task_id:uuid kind:code created_by:uuid created_at:time
task_pin: tasks | id:uuid user_id:uuid task_id:uuid org_id:uuid pinned_at:time unpinned_at:time
task_watcher: watchers | id:uuid task_id:uuid org_id:uuid user_id:uuid since:time source:code ended_at:time
  ended_by:uuid
task_mention: watchers | id:uuid org_id:uuid task_id:uuid event_id:uuid user_id:uuid by_id:uuid at:time
work_log: worklogs | id:uuid org_id:uuid task_id:uuid user_id:uuid started_at:time seconds:number created_at:time
  created_by:uuid voided_at:time voided_by:uuid replaces_id:uuid
sprint: sprints | id:uuid org_id:uuid board_id:uuid number:number state:code start_date:time end_date:time
  started_at:time started_by:uuid completed_at:time completed_by:uuid created_by:uuid created_at:time
  archived_at:time archived_by:uuid
task_due_day: dates | task_id:uuid day:time org_id:uuid wg_id:uuid at:time
task_follow: tasks | task_id:uuid org_id:uuid wg_id:uuid topic_id:uuid requested_by:uuid requested_at:time state:code
  attempts:number next_at:time finished_at:time reason:code frames:flag generation:number requested_kind:code
  rule_id:uuid run_id:uuid
task_mode: modes | task_id:uuid mode:code version:number state:code chosen_by:uuid way:code op_id:uuid
  origin_task:uuid changed_at:time changed_by:uuid reason:code driver_state:json settings_sealed:json@ciphertext
  wg_id:uuid
task_attention: attention | task_id:uuid org_id:uuid wg_id:uuid owner_id:uuid category:code reason:code
  ref_kind:code ref_id:uuid since:time seq:number subagents_total:number subagents_active:number updated_at:time
  wait_until:time asked_since:time need:code
task_counter: mainagents | org_id:uuid last:number
task_transition: tasks | task_id:uuid seq:number state:code reason:code at:time by_id:uuid
token_usage: metrics | slot:time session_id:uuid org_id:uuid user_id:uuid access:code model_id:code requests:number
  input_tokens:number output_tokens:number cache_read_tokens:number cache_write_tokens:number cost_micro_usd:number
token_usage_access_day: metrics | org_id:uuid access:code minute:number day:time h0:number h1:number h2:number
  h3:number h4:number h5:number h6:number h7:number h8:number h9:number h10:number h11:number h12:number h13:number
  h14:number h15:number h16:number h17:number h18:number h19:number h20:number h21:number h22:number h23:number
token_usage_late: metrics | id:number slot:time org_id:uuid user_id:uuid access:code tokens:number
token_usage_person_day: metrics | org_id:uuid user_id:uuid minute:number day:time h0:number h1:number h2:number
  h3:number h4:number h5:number h6:number h7:number h8:number h9:number h10:number h11:number h12:number h13:number
  h14:number h15:number h16:number h17:number h18:number h19:number h20:number h21:number h22:number h23:number
usage_counter: metrics | session_id:uuid requests:number input_tokens:number output_tokens:number
  cache_read_tokens:number cache_write_tokens:number thinking_tokens:number cost_micro_usd:number cost_basis:code
  context_used_tokens:number context_window_tokens:number last_provider:code updated_at:time
usage_model_counter: metrics | session_id:uuid model_id:code requests:number input_tokens:number
  output_tokens:number cache_read_tokens:number cache_write_tokens:number thinking_tokens:number cost_micro_usd:number
usage_daily: metrics | org_id:uuid day:time device_id:uuid cost_micro_usd:number
subscription_usage: metrics | credential_id:uuid owner_id:uuid user_id:uuid org_id:uuid session_id:uuid slot:time
  requests:number input_tokens:number output_tokens:number cache_read_tokens:number cache_write_tokens:number
subscription_usage_late: metrics | id:number slot:time credential_id:uuid org_id:uuid user_id:uuid tokens:number
subscription_usage_org_day: metrics | credential_id:uuid org_id:uuid minute:number day:time h0:number h1:number
  h2:number h3:number h4:number h5:number h6:number h7:number h8:number h9:number h10:number h11:number h12:number
  h13:number h14:number h15:number h16:number h17:number h18:number h19:number h20:number h21:number h22:number
  h23:number
subscription_usage_person_day: metrics | user_id:uuid credential_id:uuid org_id:uuid minute:number day:time h0:number
  h1:number h2:number h3:number h4:number h5:number h6:number h7:number h8:number h9:number h10:number h11:number
  h12:number h13:number h14:number h15:number h16:number h17:number h18:number h19:number h20:number h21:number
  h22:number h23:number
usage_day_fill: metrics | source:code folded_from:time folded_to:time fill_to:time
ui_health_daily: metrics | day:time version:code view:code reports:number blocks:number blocked_ms:number
  max_bucket:number
ui_health_slot: metrics | day:time version:code view:code slot:number reports:number blocks:number blocked_ms:number
  max_bucket:number
price_list: billing | version:number valid_from:time document:operator created_at:time
market_price: billing | id:number resource:code unit:code price_pico_usd:number provider:operator product:operator
  region:operator price_page:operator read_on:time valid_from:time created_at:time
reservation_counter: metrics | session_id:uuid vm_id:code vm_kind:code resource:code price_id:number quantity:number
fx_rate: billing | n:number day:time chf_per_usd_e8:number source:code set_at:time actor:code reason:operator
credit_account: billing | org_id:uuid balance_micro_usd:number booked_micro_usd:number updated_at:time
  refilled_at:time opened_at:time
credit_entry: billing | org_id:uuid n:number at:time kind:code amount_micro_usd:number balance_micro_usd:number
  reason:operator actor:code fx_n:number fx_day:time
  chf_per_usd_e8:number amount_micro_chf:number
charge: billing | id:uuid org_id:uuid wg_id:uuid task_id:uuid session_id:uuid device_id:uuid origin_seq:number
  kind:code at:time amount_micro_usd:number price_version:number quantity:json fx_n:number fx_day:time
  chf_per_usd_e8:number amount_micro_chf:number part:number triggered_by:uuid@shared
charge_pending: billing | charge_id:uuid org_id:uuid amount_micro_usd:number
charge_person_daily: shared | org_id:uuid day:time user_id:uuid kind:code amount_micro_usd:number quantity:number
prompt_withdrawal: shared | event_id:uuid task_id:uuid requested_by:uuid requested_at:time withdrawn_at:time
prompt_steps_by_time: tasks | only_row:flag since:time
prompt_route_start: tasks | session_id:uuid task_id:uuid created_at:time seq_mark:number sessions_before:number
  recorded_at:time
charge_daily: billing | org_id:uuid day:time wg_id:uuid device_id:uuid kind:code amount_micro_usd:number
  quantity:number
user_identity: auth | user_id:uuid@ids kem_pub:bytes@logs sig_pub:bytes@logs recovery_id:code created_at:time
  id_sig:bytes@logs id_invite_seq:number@logs
user_settings: settings | user_id:uuid model_access:code model_id:code locale:code updated_at:time
  fallback_own_to_dfx:flag fallback_operator_to_platform:flag theme:code work_notifications:json@watchers
  subagent_model_id:code
vm: tasks | id:code device_id:uuid wg_id:uuid state:code golden_version:code cpus:number@metrics
  memory_mib:number@metrics disk_gib:number@metrics created_at:time state_at:time upgrade:json replaced_by:code
  switch_requested_at:time switch_requested_by:uuid
wg: logs | id:uuid@ids org_id:uuid is_default:flag created_seq:number archived_seq:number
wg_access: logs | wg_id:uuid user_id:uuid access:code granted_seq:number revoked_seq:number inherited:flag
wg_device: logs | wg_id:uuid device_id:uuid assigned_seq:number unassigned_seq:number
wg_placement: tasks | wg_id:uuid device_id:uuid vm_id:code set_by:uuid set_at:time
wg_vm_policy: tasks | wg_id:uuid vm_per_task:flag set_by:uuid set_at:time
whiteboard_entry: events | id:uuid@ids org_id:uuid level:code wg_id:uuid task_id:uuid author_id:uuid
  created_event_id:uuid latest_event_id:uuid created_at:time updated_at:time deleted:flag notify:flag@notifications
"""


@dataclass(frozen=True)
class Column:
    table: str
    column: str
    category: str
    content: str


def parse(text: str = _MAP) -> dict[tuple[str, str], Column]:
    """The map: `table: category | column:content[@category] …`, continued on indented lines."""
    out: dict[tuple[str, str], Column] = {}
    joined = text.replace("\n  ", " ")
    for line in filter(None, (raw.strip() for raw in joined.splitlines())):
        head, _, body = line.partition("|")
        table, _, default = head.partition(":")
        for item in body.split():
            column, _, rest = item.partition(":")
            content, _, category = rest.partition("@")
            entry = Column(table.strip(), column, category or default.strip(), content)
            if entry.category not in CATEGORIES or entry.content not in CONTENT:
                raise ValueError(f"bad map entry {table.strip()}.{item}")
            if (entry.table, column) in out:
                raise ValueError(f"{entry.table}.{column} mapped twice")
            out[(entry.table, column)] = entry
    return out


MAP = parse()

COLUMNS_SQL = """SELECT table_name AS "table", column_name AS "column", data_type AS type
  FROM information_schema.columns WHERE table_schema = 'hub' ORDER BY table_name, ordinal_position"""


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _offending(entry: Column) -> str:
    """SQL condition: the value of `entry` is not made of tokens only."""
    col = _quote(entry.column)
    if entry.content == "code":
        return f"{col} !~ '{TOKEN}'"
    if entry.content == "codes":
        return f"EXISTS (SELECT 1 FROM unnest({col}) AS v(x) WHERE x !~ '{TOKEN}')"
    if entry.content == "lines":
        return f"EXISTS (SELECT 1 FROM regexp_split_to_table({col}, E'\\n') AS v(x) WHERE x !~ '{TOKEN}')"
    strings = f"jsonb_path_query({col}::jsonb, 'strict $.**') AS v(x) WHERE jsonb_typeof(x) = 'string'"
    keys = f"jsonb_path_query({col}::jsonb, 'strict $.** ? (@.type() == \"object\").keyvalue().key') AS k(x)"
    return (
        f"(EXISTS (SELECT 1 FROM {strings} AND x #>> '{{}}' !~ '{TOKEN}') "
        f"OR EXISTS (SELECT 1 FROM {keys} WHERE x #>> '{{}}' !~ '{TOKEN}'))"
    )


def values_sql(columns: Iterable[Column]) -> str | None:
    """One query over every checked column: `table`, `column`, `bad` (rows with a value that is not made of tokens:
    a string or, in JSON, a string or an object key). No value is returned (the report goes into the artefacts).
    None when there is nothing to check."""
    parts = []
    for entry in columns:
        if entry.content not in CHECKED:
            continue
        where = f"{_quote(entry.column)} IS NOT NULL AND {_offending(entry)}"
        source = f"hub.{_quote(entry.table)}"
        parts.append(
            f"SELECT '{entry.table}' AS \"table\", '{entry.column}' AS \"column\", "
            f"(SELECT count(*) FROM {source} WHERE {where})::int AS bad"
        )
    return " UNION ALL ".join(parts) or None


def checked(columns: Iterable[Mapping[str, Any]]) -> list[Column]:
    """The map entries of the live columns whose type fits (the ones `values_sql` may query)."""
    out = []
    for row in columns:
        entry = MAP.get((str(row["table"]), str(row["column"])))
        if entry is not None and row["type"] in CONTENT[entry.content]:
            out.append(entry)
    return out


def report(columns: Iterable[Mapping[str, Any]], bad: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """The column report: one row per live column (category with its 04 section 7 text, content type, values
    checked, offending rows) and the problems (deviations)."""
    findings = {(str(row["table"]), str(row["column"])): row for row in bad}
    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for live in columns:
        key = (str(live["table"]), str(live["column"]))
        seen.add(key)
        entry = MAP.get(key)
        row: dict[str, Any] = {"table": key[0], "column": key[1], "type": live["type"]}
        if entry is None:
            problems.append(f"{key[0]}.{key[1]}: column not in the map of 04-crypto.md section 7")
            rows.append({**row, "category": None})
            continue
        row.update(category=entry.category, section7=CATEGORIES[entry.category], content=entry.content)
        if live["type"] not in CONTENT[entry.content]:
            problems.append(f"{key[0]}.{key[1]}: type {live['type']} does not hold {entry.content}")
        found = findings.get(key)
        row["values_checked"] = entry.content in CHECKED
        if found is not None and int(found["bad"]):
            row["bad"] = int(found["bad"])
            problems.append(f"{key[0]}.{key[1]}: {found['bad']} value(s) not made of tokens")
        rows.append(row)
    for key in sorted(set(MAP) - seen):
        problems.append(f"{key[0]}.{key[1]}: mapped but not in the schema")
    categories = sorted({str(row["category"]) for row in rows if row["category"]})
    return {"columns": rows, "categories": {name: CATEGORIES[name] for name in categories}, "problems": problems}
