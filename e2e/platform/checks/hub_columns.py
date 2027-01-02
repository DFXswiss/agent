"""Column check of the hub database against the exhaustive list of what the hub sees (04-crypto.md section 7, E2E-09).

Every column of schema `hub` has one entry below: its category (`CATEGORIES`: mostly a row of 04-crypto.md section 7,
see ADR-046) and its content type (`CONTENT`). The check compares the live schema with this map - a column without an
entry, an entry without a column, or a column whose SQL type does not fit its content type is a deviation - and checks
the values of the content types `PATTERNS` names: identifiers, states, kinds, codes, hashes and signed JSON documents
(strings and object keys) consist of tokens only (`TOKEN`: no white space, nothing outside ASCII); a model ID, a route
or a target may hold any printable ASCII character but a space (`WORD`), a detail of the audit a space as well
(`PRINTABLE`). That rules out free text with spaces or non-ASCII letters in a column the map calls metadata; a single
ASCII word would pass, which is why the canary scan (`plaintext_scan.py`, whose canaries include a single-word ASCII one
per field) is the check for content itself. The other text-like content types (`clear`, `operator`, `hardware`, `host`,
`entry`) hold words by a recorded decision, and their values are not checked.
Confidential content is only allowed as ciphertext (`ciphertext` category: sealed under keys the hub never holds,
04-crypto.md section 4). This map alone holds every column; ADR-046 gives the reasons for the category of many
columns that section 7 does not name literally.

`report(columns, bad)` builds the report from the live columns (`COLUMNS_SQL`) and the result of `values_sql(...)`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

# The rows of 04-crypto.md section 7 ("What the hub sees in plaintext (exhaustive)"), the categories it has no row for
# yet (ADR-046), encrypted content and the hub's own bookkeeping.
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
    "corepulls": "Pull requests of the core repositories (ADR-1137 section 4, rule E-83) in the clear: repositories, "
    "branches, titles, authors, labels, checks and reviews, the hub's decisions and orders about them (merge, merge "
    "request, review claim, pull request record), links a device named (ADR-1316 D-2)",
    "outsidepulls": "Pull requests outside the core repositories (docs/platform/pull-request-records.md, last step of "
    "the order of the work) in the clear: repository, number, head, task, state, checks and merge of each pull request "
    "a task creates, pushes to or rebases",
    "coveredpulls": "Pull requests of every repository of a GitHub owner whose webhook posts to the hub, beside the "
    "core repositories (ADR-4518), in the clear: repositories, branches, titles, authors, labels, state, checks and "
    "reviews, and what a list shows of them",
    "corelists": "The lists of test results and response times of a core repository (ADR-2784) and the tests it skips "
    "(ADR-3234): paths, names of test runs and endpoints, results, times",
    "measuring": "Measuring runs of a core repository (ADR-2852): commits, test runs, endpoints, the lines the "
    "repository's own script printed, the text of its pull request, the download links of a run",
    "conflictfix": "Orders to fix a merge conflict of a core pull request (ADR-1088): commits, base branch, the text "
    "the hub built, state, session, times",
    "overview": "Repository overview (ADR-1035, no longer written): entry IDs, opaque tags, states, counts, times; "
    "names and bodies sealed",
    "webhooks": "GitHub's webhooks (ADR-798 addendum 1, ADR-1937): every accepted delivery in the clear (rule E-94), "
    "the hub's own hook secret, counts, and the mirror the hub derives from the deliveries (ADR-2032)",
    "opssources": "Operations sources (ADR-4755): name and public origin of each hub environment a platform operator "
    "registered, the digest of its report token, and the newest state, colour and measured values of each, with the "
    "names of the single tests of a run",
    "workflows": "Workflows and statuses (ADR-906 section 1): structure, positions, conditions, resolutions, boards; "
    "names sealed",
    "issuetypes": "Issue types, the hierarchy and keys (ADR-906 section 2): level, icon code, colour name, parents, "
    "key numbers; names and prefixes sealed",
    "automations": "Automation rules (ADR-906 section 8): trigger, conditions and actions as IDs, codes and numbers, "
    "runs, offers",
    "deploys": "Deploy approvals (ADR-849) and the one-step release (ADR-1821): targets, keys, mailbox entries, the "
    "release text, its approvals and signatures, the facts of the release pull request",
    "directmessages": "Direct messages (ADR-1050): IDs, persons, times, sizes, readers; text and key sealed",
    "prodlogs": "Production logs (ADR-775): released workgroups, the LogQL text and bounds of each query, its outcome",
    "milestones": "Milestones (ADR-1049): IDs, responsible person, target day, time and zone, states and reason codes; "
    "title, goal and items sealed",
    "monitors": "Monitors (ADR-940, ADR-1495): state, schedule, brakes, digests of hits, the hub's own fixed message "
    "text; check, result and kept state sealed",
    "cichecks": "Placed CI checks (ML-20): devices, session, cores, ticket, state, reasons, times; order and result "
    "sealed",
    "platformkey": "Platform key (ADR-470): certificates of its epochs, who holds which wrap; the wraps are ciphertext",
    "vault": "Agent vault (ADR-101, ADR-904): collection, kind, version, policy IDs and tool names, holds and "
    "releases; names and fields sealed",
}

# Content type → SQL types it may have.
CONTENT: dict[str, frozenset[str]] = {
    "uuid": frozenset({"uuid"}),
    "time": frozenset({"timestamp with time zone", "time without time zone", "date"}),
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
    # one word of printable ASCII: a model ID (it may hold `@`), a route with its parameters in braces, ranges of
    # positions, `owner/name#number`; and a list of such words
    "word": frozenset({"text"}),
    "words": frozenset({"ARRAY"}),
    "json": frozenset({"jsonb", "text"}),  # a JSON document whose strings are tokens (signed entries, headers)
    # the detail of an audit row, whose strings the schemas of `agent_hub.audit.detail_schemas` bound: tokens, a route,
    # and the filter of a read of the DFX database, which holds spaces
    "detail": frozenset({"jsonb"}),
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
    # a name or text the hub holds in the clear by the decision its category names (a title, a branch, a login, a
    # label, a release text, a LogQL query, the archived values of a row): not made of tokens, so its values are not
    # checked. Never for content `00-overview.md` section 3 calls confidential
    "clear": frozenset({"text", "jsonb", "ARRAY"}),
}
TOKEN = r"^[A-Za-z0-9_.:/+=-]*$"
WORD = r"^[!-~]*$"
PRINTABLE = r"^[ -~]*$"
# Content type → the pattern every one of its values (string, item, line, JSON string or object key) has to match.
PATTERNS = {
    "code": TOKEN,
    "codes": TOKEN,
    "json": TOKEN,
    "lines": TOKEN,
    "word": WORD,
    "words": WORD,
    "detail": PRINTABLE,
}

# table: default category | column:content[@category] ...
_MAP = """
audit: audit | seq:number at:time actor_id:uuid actor_kind:code action:code result:code org_id:uuid wg_id:uuid
  task_id:uuid session_id:uuid device_id:uuid target_kind:code target_id:code detail:detail event_id:uuid prev_hash:code
  hash:code agent_id:uuid@agents on_behalf_of:uuid@mainagents
agent: agents | id:uuid user_id:uuid kem_pub:bytes sig_pub:bytes state:code bundle_ct:bytes@ciphertext
  label_ct:bytes@ciphertext claim_hash:bytes claim_misses:number source:code source_net:code created_at:time
  expires_at:time confirmed_at:time claimed_at:time last_used_at:time revoked_at:time replaces:uuid
  remote:flag nonce:bytes handover_ct:bytes@ciphertext own_identity:flag held_identity:flag gen:number cert:bytes
  user_ct:bytes@ciphertext session_id:uuid revoked_reason:code device_id:uuid device_sig:bytes handover_sig:bytes
  vm_claim:code vm_claim_at:time vm_claim_outcome:code vm_claim_missing_since:time
  confirmed_by:uuid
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
release_total: corepulls | person_id:uuid repo:code number:number reviews:number places:number until:time
release_total_due: corepulls | id:number person_id:uuid org_id:uuid
release_update: placement | release_id:uuid@ids device_id:uuid org_id:uuid@ids wg_id:uuid@ids commit_sha:code
  state:code reason:code exit_status:number runner_sha:code ordered_at:time updated_at:time
renewal_handover: credentials | id:uuid device_id:uuid executor_id:uuid executor_seq:number subscription_id:uuid
  owner_id:uuid base_version:number sealed:bytes@ciphertext sig:bytes created_at:time confirmed_at:time
  confirmed_by:uuid outcome:code kind:code generation:code generation_sig:bytes confirmed_generation:code
  reopened:flag reopened_at:time
minted_handover: credentials | id:uuid device_id:uuid executor_id:uuid executor_seq:number owner_id:uuid ref:code
  sealed:bytes@ciphertext sig:bytes created_at:time confirmed_at:time confirmed_by:uuid outcome:code
central_route: operations | id:number operation_id:uuid session_id:uuid device_id:uuid type:code executor_id:uuid
  executor_seq:number routed_at:time
central_transfer: operations | id:number operation_id:uuid session_id:uuid step:code kind:code device_id:uuid
  executor_id:uuid boot_key:bytes boot_sig:bytes at:time
central_channel: operations | id:number executor_id:uuid url:code reported_at:time
ceremony: auth | id:uuid kind:code challenge:bytes user_id:uuid@ids invite_id:code@logs hub_value:bytes
  created_at:time expires_at:time used_at:time pairing_id:uuid@agents agent_id:uuid
community_epoch: community | epoch:number key_check:bytes created_by:uuid created_at:time
community_member: community | user_id:uuid joined_at:time last_read_seq:number muted_at:time muted_by:uuid
community_message: community | seq:number id:uuid author_id:uuid epoch:number created_at:time ct_bytes:number
  header:json ct:bytes@ciphertext sig:bytes deleted_at:time deleted_as:code deleted_by:uuid
community_moderator: community | user_id:uuid granted_at:time
community_reader: community | reader_id:uuid joined:flag posted:flag last_read_seq:number unread:number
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
  released_at:time
credential: credentials | id:uuid owner_id:uuid kind:code version:number epoch:number header_text:json
  ct:bytes@ciphertext sig:bytes updated_at:time owner_kind:code created_at:time is_primary:flag
  address:code@ciphertext address_epoch:number address_legacy:flag record_digest:bytes ended_version:number
  login_at:time login_kept_version:number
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
  retired_at:time retired_by:uuid retire_reason:operator vm_class:code@metrics runner_version:number@metrics
  runner_below_since:time@metrics free_milli:number@metrics free_binding:code@metrics
device_enrollment: logs | invite_id:code device_id:uuid request:json created_at:time certified_at:time
device_load: metrics | device_id:uuid measured_at:time cpu_use_pct:number memory_use_pct:number score:number
  free_milli:number free_binding:code free_cpu_milli:number free_memory_milli:number free_disk_milli:number
device_presence: metrics | device_id:uuid hub_instance:code connected_at:time last_heartbeat_at:time
  inbox_drained:uuids disconnected_at:time
  runner_reported:flag reported_states:json@tasks worked_at:json@tasks
  operations_waiting:json@operations
device_request: operations | id:uuid user_id:uuid device_id:uuid kind:code state:code envelope:json@ciphertext
  created_at:time expires_at:time org_id:uuid slot:uuid
  credential_id:uuid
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
  installation_id:number account_id:number head_read_installation_id:number head_read_account_id:number
  further_installations:json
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
  received_through:time guest_root_used_bytes_max:number guest_root_avail_bytes_min:number
  guest_task_used_bytes_max:number guest_task_avail_bytes_min:number guest_root_inodes_free_min:number
  guest_task_inodes_free_min:number disk_avail_bytes_min:number host_work_avail_bytes_min:number disk_probed:number
  disk_missing:number
metric_rollup_2h: metrics | entity_kind:code entity_id:code ts:time device_id:uuid samples:number cpu_samples:number
  cpu_sum:number mem_used_samples:number mem_used_sum:number mem_limit_samples:number mem_limit_sum:number
  cpu_seconds:number cpu_core_seconds:number
metric_rollup_cursor: metrics | id:number received_through:time folded_through:time coarse_before:time
  steps_before:time usage_before:time hours_before:time fleet_marked_through:time
device_capacity_step: metrics | device_id:uuid step:number ts:time cpu_ratio:number mem_used_bytes:number
  mem_limit_bytes:number
fleet_device_step: metrics | device_id:uuid step:number ts:time measurements:number figures:number
  cpu_use_sum:number memory_use_sum:number disk_use_milli_sum:number use_milli_sum:number cores:number
  free_pct:number free_cpu_pct:number free_memory_pct:number free_disk_pct:number
fleet_platform_step: metrics | step:number ts:time devices:number measured:number cores:number
  use_core_milli:number core_seconds:number free_pct:number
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
  mem_psi_full_avg10:number mem_psi_full_avg60:number oom_kills:number mem_state:code mem_alarms:codes
  cpu_busy_ratio:number cpu_job_busy_ratio:number cpu_psi_some_avg10:number cpu_psi_some_total_usec:number
  load1:number cpu_probe:code
  disk_host_probe:code disk_guest_probe:code disk_avail_bytes:number host_work_total_bytes:number
  host_work_used_bytes:number host_work_avail_bytes:number guest_root_total_bytes:number guest_root_used_bytes:number
  guest_root_avail_bytes:number guest_root_inodes_free:number guest_task_total_bytes:number
  guest_task_used_bytes:number guest_task_avail_bytes:number guest_task_inodes_free:number
job_memory: metrics | device_id:uuid job_id:code run_id:code workvm_id:code session_id:uuid started_at:time
  ended_at:time interval_ms:number step_ms:number peak_bytes:number oom_kills:number samples:json received_at:time
  disk:json
notification: notifications | id:uuid recipient_id:uuid kind:code org_id:uuid wg_id:uuid task_id:uuid ref:code
  created_at:time read_at:time
operation: operations | id:uuid org_id:uuid wg_id:uuid task_id:uuid session_id:uuid device_id:uuid actor_id:uuid
  type:code state:code error_code:code retryable:flag dedupe_epoch:number dedupe_tag:code duplicate_of:uuid
  attempt:number params_event_id:uuid result_event_id:uuid created_at:time decided_at:time started_at:time
  finished_at:time github_identity:uuid triggered_by:uuid executor_id:uuid boot_key:bytes boot_sig:bytes
  handed_to:uuid handed_object:uuid handed_mib:number mirror_target:bytes test_vm:code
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
support_people_due: support | id:uuid joined_ids:uuids left_ids:uuids org_ids:uuids at:time
support_person: support | user_id:uuid active:flag name:operator changed_at:time
support_release: support | wg_id:uuid org_id:uuid access:code granted_seq:number granted_at:time
pr_link: contexts | wg_id:uuid@ids epoch:number tag:code task_id:uuid@ids session_id:uuid@ids created_at:time
  sealed:code@ciphertext linked_by:uuid@ids outcome:code outcome_at:time outcome_seen_at:time assignee_id:uuid@ids
  same_epoch:number same_tag:code
pr_link_watch: contexts | wg_id:uuid@ids epoch:number tag:code state:code conflict_key:code checked_at:time
  polled_at:time conflict_since:time told_key:code told_at:time told_session_id:uuid@ids conflict_at:time reason:code
  text_codes:codes text_at:time
  repo_id:uuid@corepulls number:number@corepulls text_mark:code
pr_link_notice: contexts | wg_id:uuid@ids epoch:number tag:code task_id:uuid@ids conflict_key:code
  sealed:code@ciphertext created_at:time
pr_involvement: contexts | id:uuid@ids wg_id:uuid@ids epoch:number tag:code task_id:uuid@ids session_id:uuid@ids
  user_id:uuid@ids role:code sealed:code@ciphertext at:time created_at:time
principal: ids | id:uuid kind:code created_at:time disabled_at:time
quota_snapshot: metrics | owner_id:uuid window:code used_percent:number resets_at:time severity:code
  fetched_at:time device_id:uuid whole_at:time mark:code shown_at:time
subscription_quota: metrics | credential_id:uuid owner_id:uuid windows:json unreadable:flag fetched_at:time
  device_id:uuid unreadable_since:time whole_at:time windows_at:json mark:code shown_at:time
subscription_use: credentials | credential_id:uuid owner_id:uuid pool:flag orgs:json set_at:time
subscription_account: credentials | credential_id:uuid owner_id:uuid account_ref:code seen_at:time source:code
subscription_need: metrics | credential_id:uuid owner_id:uuid cause:code blocker:code since:time fetched_at:time
  device_id:uuid record_version:number
subscription_failure: metrics | credential_id:uuid owner_id:uuid cause:code failed_at:time
  device_id:uuid
renewal_claim: credentials | credential_id:uuid device_id:uuid version:number claimed_at:time
  claim_id:uuid
quota_unopened: metrics | credential_id:uuid device_id:uuid version:number failed_at:time
mailbox_use: credentials | credential_id:uuid owner_id:uuid wgs:json set_at:time
personal_rules_use: credentials | credential_id:uuid owner_id:uuid wg_id:uuid set_at:time
telegram_bot_use: credentials | id:uuid credential_id:uuid owner_id:uuid bot_id:number state:code refused:number
  blocked:number state_at:time device_id:uuid claimed:flag removed_at:time
quota_unreadable: metrics | owner_id:uuid since:time device_id:uuid refused_at:time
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
subscription_overview: metrics | user_id:uuid org_ids:uuids releases:json tenths:numbers paused:codes
  lowest_free_percent:number low_runs_again_at:time zone:code day:time tokens:json tokens_prepared:flag computed_at:time
alert_state: metrics | rule:code labels:json state:code rank:number listed:flag since:time value:number reason:code
  evaluated_at:time stale_at:time
alert_input: metrics | metric:code at:time labels:json value:number
subscription_course: metrics | credential_id:uuid step:number owner_id:uuid since:time at:times general:numbers
  fable:numbers
operator_course: metrics | device_id:uuid label:operator step:number since:time at:times read:flags general:numbers
  fable:numbers
dfx_issuer: billing | device_id:uuid announced_at:time
dfx_key: billing | request_id:uuid org_id:uuid device_id:uuid requested_at:time issuer_device_id:uuid key_ref:code
  envelope:code@ciphertext issued_at:time booked_micro_usd:number booked_at:time revoked_at:time closed_at:time
dfx_key_cost: billing | device_id:uuid session_id:uuid org_id:uuid cost_micro_usd:number
request_nonce: auth | key_id:code nonce:code seen_at:time
  owner_kind:code owner_id:uuid
schema_version: internal | version:number name:code checksum:code applied_at:time
scope_epoch: logs | scope:code scope_id:uuid epoch:number created_at:time created_seq:number
scope_head: events | scope_id:uuid scope:code seq:number
session: tasks | id:uuid task_id:uuid org_id:uuid wg_id:uuid owner_id:uuid device_id:uuid vm_id:code
  parent_session_id:uuid origin_operation_id:uuid depth:number state:code state_reason:code model_access:code
  model_id:word agent_kind:code agent_version:code estimate_ms:number created_at:time ready_at:time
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
  requested_model:word subagent_setting_model:word
  github_wait_until:time github_wait_at:time bound_family:code bound_model_id:word outside_claimed_at:time
  outside_claim_position:number overflow_at:time compaction_started_at:time compaction_finished_at:time
  turn_failed_at:time turn_finished_at:time answered_at:time context_fact_received_at:time retry_wait_until:time
  retry_wait_at:time requested_by_role:flag@profiles retry_of:uuid active_at:time parent_device_id:uuid
  join_vm_id:code meaning:json checked_turn_seq:number rest_seq:number rest_workspace:code rest_terminal:flag
  rest_at:time worked_turn_seq:number terminal_attaches:number rest_attaches:number
session_ping: notifications | id:uuid session_id:uuid kind:code level:code ref:code created_at:time
  delivered_at:time attempts:number next_at:time gave_up_at:time gave_up_reason:code step_ended_at:time
step_wake_cursor: notifications | id:number looked_at:time
device_ping_turn: notifications | device_id:uuid round_at:time turn_ends_at:time from_ping:uuid to_ping:uuid
session_transition: tasks | session_id:uuid seq:number state:code reason:code at:time received_at:time
  reported_by:uuid ready_since:time ahead:flag
session_release: tasks | session_id:uuid seq:number kind:code at:time requested_at:time target:uuid cut:flag
  event_id:uuid need_mib:number@metrics outcome:code closed_at:time
session_access: tasks | session_id:uuid seq:number kind:code source:code key:code wait:json cause:json applied:flag
  decided_at:time placed_at:time crossed:flag
access_decision: tasks | id:uuid session_id:uuid seq:number org_id:uuid device_id:uuid trigger:code kind:code
  source:code chosen:code wait:json reason:code candidates:json applied:flag decided_at:time
access_observation: tasks | id:uuid session_id:uuid seq:number org_id:uuid device_id:uuid access_key:code
  status:code model:word effect:code at:time received_at:time
  retry_after:number record_version:number
access_limit: tasks | id:uuid access_key:code kind:code model:word identity:code at:time until:time ended_at:time
  org_id:uuid session_id:uuid device_id:uuid created_at:time reason:code ended_by:code
task: tasks | id:uuid org_id:uuid wg_id:uuid owner_id:uuid state:code state_reason:code created_at:time
  state_at:time last_activity_at:time closed_at:time placement_device_id:uuid placement_vm_id:code
  github_identity:uuid model_consent:flag agent_profile:json@profiles analysis:json
  number:number@mainagents status:code urgency:code assignee_id:uuid topic_id:uuid request_operation_id:uuid
  completed_by:code moved_at:time move_after_turn:time estimate_seconds:number@worklogs
  remaining_seconds:number@worklogs start_date:time@dates due_date:time@dates sprint_id:uuid@sprints
  points:number@sprints spent_seconds:number@worklogs
  model_id:word status_id:uuid@workflows resolution_id:uuid@workflows status_at:time@workflows handling:code
  model_by_role:flag issue_type:code@issuetypes type_id:uuid@issuetypes parent_id:uuid@issuetypes
  color:code@issuetypes rank:code count_xid:number open_todos:number opener_id:uuid agent_program:code
  waits:json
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
attention_org_total: attention | person_id:uuid of:code org_id:uuid tasks:number others:number
attention_org_due: attention | id:number person_id:uuid org_id:uuid closed_wg:uuid
task_attention: attention | task_id:uuid org_id:uuid wg_id:uuid owner_id:uuid category:code reason:code
  ref_kind:code ref_id:uuid since:time seq:number subagents_total:number subagents_active:number updated_at:time
  wait_until:time asked_since:time need:code
  count_xid:number hub_next:code stands_since:time cause_since:time standstill_since:time
task_counter: mainagents | org_id:uuid last:number
  rank_last:number rank_offset:number
task_transition: tasks | task_id:uuid seq:number state:code reason:code at:time by_id:uuid
token_usage: metrics | slot:time session_id:uuid org_id:uuid user_id:uuid access:code model_id:word requests:number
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
usage_model_counter: metrics | session_id:uuid model_id:word requests:number input_tokens:number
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
user_settings: settings | user_id:uuid model_access:code model_id:word locale:code updated_at:time
  fallback_own_to_dfx:flag fallback_operator_to_platform:flag theme:code work_notifications:json@watchers
  subagent_model_id:word
vm: tasks | id:code device_id:uuid wg_id:uuid state:code golden_version:code cpus:number@metrics
  memory_mib:number@metrics disk_gib:number@metrics created_at:time state_at:time upgrade:json replaced_by:code
  switch_requested_at:time switch_requested_by:uuid
  taken_at:time upgrade_shown:json
wg: logs | id:uuid@ids org_id:uuid is_default:flag created_seq:number archived_seq:number
  session_vm_cpus:number
wg_access: logs | wg_id:uuid user_id:uuid access:code granted_seq:number revoked_seq:number inherited:flag
wg_device: logs | wg_id:uuid device_id:uuid assigned_seq:number unassigned_seq:number
wg_placement: tasks | wg_id:uuid device_id:uuid vm_id:code set_by:uuid set_at:time
wg_vm_policy: tasks | wg_id:uuid vm_per_task:flag set_by:uuid set_at:time
whiteboard_entry: events | id:uuid@ids org_id:uuid level:code wg_id:uuid task_id:uuid author_id:uuid
  created_event_id:uuid latest_event_id:uuid created_at:time updated_at:time deleted:flag notify:flag@notifications
access_candidate: tasks | org_id:uuid platform:flag credential_id:uuid owner_id:uuid named:flag pooled:flag
  record_version:number record_updated_at:time use_set_at:time verdict:code author_key:bytes mac:bytes key_id:code
  built_at:time
access_candidate_list: tasks | org_id:uuid platform:flag log_seq:number platform_seq:number uses:number
  uses_set_at:time releases:number mac:bytes key_id:code built_at:time
access_pending: tasks | occasion:code subject:clear trigger:code user_id:uuid kind:code record_id:uuid removed:flag
  pos:number requested_at:time decided_at:time attempts:number retry_at:time
approval_passkey: auth | credential_id:bytes user_id:uuid public_key:bytes sign_count:number created_at:time
  retired_at:time
audit_count: audit | wg_id:uuid org_id:uuid minutes:number start:time action:code result:code rows:number
  first_seq:number last_seq:number
audit_count_closed: audit | wg_id:uuid org_id:uuid minutes:number start:time action:code result:code rows:number
  first_seq:number last_seq:number
audit_count_cursor: audit | id:number seq:number
audit_count_open: audit | wg_id:uuid org_id:uuid minutes:number start:time action:code result:code rows:number
  first_seq:number last_seq:number
audit_piece_window: audit | id:number route:word object_id:uuid actor_id:uuid actor_kind:code org_id:uuid wg_id:uuid
  task_id:uuid session_id:uuid device_id:uuid agent_id:uuid opened_at:time last_at:time positions:word requests:number
  repeated:json ended_at:time written_at:time
audit_prefix_count: audit | wg_id:uuid org_id:uuid prefix:code minutes:number start:time rows:number first_seq:number
  last_seq:number
audit_read_wait: audit | id:number at:time actor_id:uuid actor_kind:code action:code result:code org_id:uuid wg_id:uuid
  task_id:uuid session_id:uuid device_id:uuid target_kind:code target_id:code detail:detail event_id:uuid agent_id:uuid
  on_behalf_of:uuid chained_seq:number
auto_merge_order: corepulls | id:uuid org_id:uuid wg_id:uuid person_id:uuid repo:code base:clear until:time set_by:uuid
  set_at:time ended_by:uuid ended_at:time
auto_merge_release: corepulls | wg_id:uuid org_id:uuid enabled:flag identity_id:uuid set_by:uuid set_at:time
auto_merge_state: corepulls | wg_id:uuid epoch:number tag:code state:code reason:code head_key:code facts_key:code
  attempt:uuid refusals:number updated_at:time restarted:flag classed:flag dispatched:code method:code readied:code
  told_key:code ordered:uuid reason_detail:clear head_sha:code class_reason:code handed:uuid untold:clear
  noted:codes
automation_cursor: automations | id:number seq:number at:time paused:flag held_seq:number held_tries:number
automation_offer: automations | id:uuid rule_id:uuid run_id:uuid org_id:uuid wg_id:uuid task_id:uuid offered_to:uuid
  created_at:time state:code answered_by:uuid answered_at:time
automation_rule: automations | id:uuid org_id:uuid topic_id:uuid trigger:code trigger_field:code condition:clear
  actions:clear state:code version:number saved_by:uuid saved_at:time created_by:uuid created_at:time archived_by:uuid
  archived_at:time since_seq:number
automation_run: automations | id:uuid rule_id:uuid rule_version:number org_id:uuid wg_id:uuid task_id:uuid trigger:code
  seq:number event_key:clear chain_id:uuid depth:number outcome:code acted_as:uuid at:time
base_take: corepulls | id:uuid org_id:uuid pull_id:uuid request_id:uuid repo:code number:number base:clear
  head_sha:code base_tip:code merge_base:code common:clear own:clear round:number state:code reason:code taken_at:time
  held_until:time sent_at:time
board: workflows | id:uuid org_id:uuid topic_id:uuid mode:code swimlane:code position:number version:number
  created_by:uuid created_at:time updated_by:uuid updated_at:time archived_at:time estimate_unit:code
board_column: workflows | id:uuid board_id:uuid org_id:uuid position:number wip_max:number archived_at:time
board_column_status: workflows | id:uuid board_id:uuid column_id:uuid org_id:uuid status_id:uuid category:code
  added_at:time ended_at:time
browser_live: operations | session_id:uuid browser_id:code seq:number frame:json@ciphertext received_at:time
browser_watch: operations | session_id:uuid instance:code until:time kbps:number
build_rule: operations | id:uuid version:number label:code removed:flag rule:json created_at:time sig:bytes
  stored_at:time
central_build: operations | id:uuid seq:number rule_id:uuid version:number label:code image:clear head:code state:code
  reason:code executor_id:uuid device_id:uuid placements:number retries:number size:number sha256:code at:time n:number
  digest:code tag:code
central_build_read: operations | id:number rule_id:uuid head:code failure:code failure_text:clear status:number
  quota_remaining:number quota_limit:number quota_reset:time at:time
central_secret: operations | id:uuid version:number device_id:uuid kind:code name:code created_at:time
  sealed:bytes@ciphertext sig:bytes stored_at:time
charge_cover: billing | charge_id:uuid org_id:uuid at:time amount_micro_usd:number purchased_micro_usd:number
  other_micro_usd:number uncovered_micro_usd:number
child_jobs: tasks | id:uuid session_id:uuid reported_at:time ended_at:time
child_prompt: tasks | operation_id:uuid session_id:uuid routed_at:time accepted_at:time refusal:code
ci_handover: cichecks | id:uuid org_id:uuid wg_id:uuid task_id:uuid session_id:uuid source_id:uuid target_id:uuid
  object_id:uuid memory_mib:number state:code cancel:code outcome:json started_at:time created_at:time updated_at:time
ci_check: cichecks | id:uuid head_id:uuid org_id:uuid name:code place:number command:clear cwd:clear
  cpus:number timeout_seconds:number n:number attempt:number held:flag state:code reason:code not_before:time
  counts:json exit_code:number duration_ms:number url:clear url_at:time posted:clear created_at:time started_at:time
  ended_at:time base_url:clear
ci_controller: cichecks | id:number heard_at:time seen_at:time leads:flag
ci_head: cichecks | id:uuid org_id:uuid repo_id:uuid number:number head_sha:code base:clear digest:code wg_id:uuid
  task_id:uuid session_id:uuid priority:number invalid:clear state:code reason:code posted:clear post_after:time
  settled_at:time created_at:time ended_at:time base_sha:code basis:code
ci_placement: cichecks | id:uuid source_id:uuid ticket:code session_id:uuid wg_id:uuid epoch:number cpus:number
  memory_mib:number order_sealed:code@ciphertext target_id:uuid refused:uuids state:code reason:code cancel:code
  result_sealed:code@ciphertext created_at:time placed_at:time started_at:time ended_at:time check_id:uuid
  priority:number result:json waits:json task_id:uuid
ci_creation: cichecks | id:uuid org_id:uuid device_id:uuid repo:code head_sha:code name:code sent_at:time
  attempts:number attempted_at:time sent:code granted:number reason:code unproven:codes
ci_report: cichecks | id:uuid head_id:uuid org_id:uuid name:code n:number check_run_id:number phase:code said:clear
  asked_at:time ended_at:time failure:code
ci_start: corepulls | id:uuid org_id:uuid wg_id:uuid repo:code number:number head_sha:code checks:clear actor_id:uuid
  state:code reason:code created_at:time ended_at:time device_id:uuid rerun:flag past_review:flag
  unserved_by:uuid by_admin:flag waiting:code by_hub:flag
ci_wait: cichecks | source_id:uuid wg_id:uuid cpus:number asked_at:time
context_start_failure: contexts | session_id:uuid task_id:uuid object_id:uuid failed_at:time
coordinator_figures: modes | id:uuid org_id:uuid wg_id:uuid question:code tasks:uuids since:time until:time
  asked_by:uuid asked_at:time state:code attempts:number computed_at:time figures:json
core_base_move: corepulls | repo_id:uuid name:clear org_id:uuid moved:number moved_at:time
core_branch: corepulls | id:uuid org_id:uuid repo_id:uuid name:clear listed_at:time unlisted_at:time head_sha:code
  ci:code ci_counts:json read_at:time pushed_sha:code linear_since:time lists_sha:code light_state:code
  light_since:time delivered_pushes:number
core_branch_head: corepulls | branch_id:uuid org_id:uuid head_sha:code before_sha:code seen_at:time kinds:codes
  green_at:time unsure:codes green_kinds:codes
core_branch_notice: corepulls | red_id:uuid side:code org_id:uuid at:time ref:clear told:uuids state:code
  attempts:number tried_at:time place:number free_at:time
core_branch_place: corepulls | repo_id:uuid name:clear org_id:uuid present:flag at:time pushed_at:time
  pushed_from:time pushed_until:time deleted_from:time deleted_until:time judged_at:time
core_branch_red: corepulls | id:uuid org_id:uuid branch_id:uuid since:time head_sha:code checks:clear ended_at:time
  green_sha:code checks_total:number
core_branch_red_cause: corepulls | id:uuid org_id:uuid red_id:uuid kind:code reason:code since:time ended_at:time
  entries:json entries_total:number first_red_sha:code last_good_sha:code unjudged:number pulls:numbers
  pulls_unnamed:number checks:clear before_lists:flag late_checks:clear pulls_total:number
core_branch_repair: corepulls | id:uuid org_id:uuid repo_id:uuid cause_id:uuid state:code reason:code attempt:number
  shares_id:uuid run_id:uuid head_sha:code since:time next_at:time ended_at:time held_since:time
core_branch_repair_order: corepulls | id:uuid org_id:uuid repair_id:uuid kind:code attempt:number task_id:uuid
  ordered_at:time delivered_at:time delivered_by:uuid session_id:uuid failed_at:time failed:code task_created:flag
core_branch_repair_owner: corepulls | repo_id:uuid org_id:uuid owner_id:uuid wg_id:uuid set_by:uuid set_at:time
core_branch_rule: corepulls | id:uuid org_id:uuid repo:code tests_check:clear times_check:clear list_branches:clear
  carriers:clear ignored_checks:clear stuck_minutes:number lists_after_checks:flag set_at:time
core_check: corepulls | id:uuid org_id:uuid repo_id:uuid head_sha:code kind:code workflow:clear name:clear status:code
  conclusion:code github_id:number started_at:time completed_at:time updated_at:time heavy:flag read_at:time
  counted_at:time known_at:time paired_at:time
core_default_answer: corepulls | org_id:uuid repo_id:uuid base:code wanted_at:time number:number cycle:number
  asked_at:time contained_at:time due_at:time named_at:time
core_default_head: corepulls | id:number org_id:uuid repo_id:uuid branch:clear sha:code line:number at:time read:flag
  stamp:number checked:number clean:flag
core_head_light: corepulls | repo_id:uuid head_sha:code org_id:uuid number:number workflows:clear state:code
  description:clear target_url:clear run_id:number posted_at:time tries:number next_at:time failure:code
  form:code check_run_id:number
core_head_write: corepulls | operation_id:uuid org_id:uuid task_id:uuid repo_id:uuid branch:clear head_sha:code
  before_sha:code created:flag boundaries:codes at:time base_sha:code
core_list: corelists | org_id:uuid repo_id:uuid branch:clear list:code path:clear seen_sha:code seen_at:time
  failed_at:time blob_sha:code written_at:time refused_sha:code refused:code asked_at:time
core_list_row: corelists | org_id:uuid repo_id:uuid branch:clear list:code entry:clear state:code at:time
  duration:number cores:number result:code ignored_until:time ignored_unreadable:flag gone_at:time
  maximum:number
core_merge_rule: corepulls | org_id:uuid repo:code base:clear merge_after:code pulls:code set_by:uuid set_at:time
  repair_ignores:flag verified_rows:flag database_notice:flag
core_pull: corepulls | id:uuid org_id:uuid repo_id:uuid number:number title:clear author:clear draft:flag labels:clear
  state:code base:clear head:clear head_sha:code merged_by:clear created_at:time updated_at:time merged_at:time
  closed_at:time review_decision:code mergeable:code mergeable_head_sha:code mergeable_base_sha:code
  mergeable_current:flag mergeable_pending_since:time ci:code ci_counts:json review1_count:number review1_result:code
  review1_head_sha:code review1_on_head:flag review2_count:number review2_result:code review2_head_sha:code
  review2_on_head:flag comments:number comment_id:number comment_author:clear comment_at:time class:code counted:flag
  merge_ready:flag release:flag read_at:time written_by:code delivery_seq:number claimed:flag changed_at:time
  review2_model:word node_id:code responsible_task:uuid changed_files:number changed_files_head:code
  open_blockers:number todos_left:number contained_open_todos:number record_agreed:number record_differed:number
  decision_hold:json merge_hold:json shown_merge_ready:flag shown_class:code github_id:number
core_pull_build_hour: corepulls | hour:time job:code trigger:code mirror:code reason:code missing:code outcome:code
  builds:number requests:number counted:number not_modified:number
core_pull_change: corepulls | id:uuid org_id:uuid repo_id:uuid number:number at:time kind:code from_value:clear
  to_value:clear cause:code delivery_seq:number
core_pull_decision: corepulls | repo_id:uuid number:number org_id:uuid head_sha:code assessed_sha:code verdict:code
  blockers:clear rule_version:code assessed_at:time facts_built_at:time source_changed_at:time freeze_revision:number
  repo_revision:number rules:clear ready_sha:code blockers_total:number shown_rules:clear shown_facts_built_at:time
core_pull_facts: corepulls | repo_id:uuid number:number org_id:uuid head_sha:code base_ref:clear facts:clear
  checks_read:flag merge_sha:code failure:code built_at:time source_read_at:time proven_at:time
core_pull_ignore: corepulls | id:uuid org_id:uuid user_id:uuid core_pull_id:uuid created_at:time removed_at:time
  removed_by:uuid
core_pull_intent: corepulls | id:uuid org_id:uuid repo_id:uuid number:number head_sha:code kind:code key:code mode:code
  detail:clear recorded_at:time
core_pull_intent_run: corepulls | id:uuid org_id:uuid key:code outcome:code ran_at:time
core_pull_awaited: corepulls | repo_id:uuid number:number org_id:uuid head_sha:code runs:json unordered:flag at:time
core_pull_acts: corepulls | pull_id:uuid org_id:uuid state:code head_sha:code author_id:number acts:json changed_at:time
core_pull_merge_after: corepulls | pull_id:uuid org_id:uuid level:code releasable:flag release:json stored_at:time
core_pull_next: corepulls | pull_id:uuid org_id:uuid wgs:uuids work:json outside:json changed_at:time
core_pull_shown: corepulls | pull_id:uuid org_id:uuid repo_id:uuid number:number counted:flag state:code rank:number
  blockers:codes next:code age_hours:number release:flag task_id:uuid wg_id:uuid person_id:uuid created_at:time
  changed_at:time wgs:uuids work:json outside:json stored_at:time merge_hold:clear
core_pull_counted: corepulls | org_id:uuid repos:json size:number uncounted:number known:flag
  counted_at:time
core_repo_worked: corepulls | repo_id:uuid org_id:uuid worked_at:time
core_pull_figure: corepulls | id:number org_id:uuid wg_id:uuid person_id:uuid age:code kind:code name:code key:code
  value:number stored_at:time
core_pull_person_figure: corepulls | id:number org_id:uuid reach:uuid who:code age:code kind:code name:code key:code
  value:number stored_at:time
pull_life: coveredpulls | repo_id:uuid number:number org_id:uuid created_at:time opened:times closed:times
  ended_at:time task_id:uuid stored_at:time
pull_life_repo: coveredpulls | repo_id:uuid org_id:uuid read_at:time due_at:time counted_at:time failure:code
  failed_at:time github_id:number held_since:time
pull_course: corepulls | org_id:uuid repos:uuid wgs:uuids reaches:uuids ends_at:time ready:flag built_at:time
  reads:uuid
pull_course_line: corepulls | id:number org_id:uuid reach:uuid who:code age:code points:numbers stored_at:time
core_pull_open_slot: corepulls | org_id:uuid slot:time state:code state_aged:code
core_pull_open_point: corepulls | id:number org_id:uuid wg_id:uuid person_id:uuid slot:time open:number
  older_24h:number older_3d:number older_7d:number
core_pull_open_window: corepulls | org_id:uuid days:number age:code first_at:time latest_at:time begins:time ends:time
  slots:number complete:number gaps:number absent:number stale:flag age_since:time coverage:json
core_pull_open_person: corepulls | snapshot_id:uuid org_id:uuid slot:time person_id:uuid wg_id:uuid open:number
  older_24h:number older_3d:number older_7d:number
core_pull_open_snapshot: corepulls | id:uuid org_id:uuid slot:time at:time repos:codes total:number uncounted:number
  complete:flag unattributed:number older_24h:number older_3d:number older_7d:number
core_pull_order: corepulls | id:uuid org_id:uuid repo_id:uuid number:number head_sha:code task_id:uuid kind:code
  session_id:uuid ordered_at:time delivered_at:time delivered_by:uuid review2_model:code
  refused:codes next_step:code silent_since:time retired_at:time retired_session:uuid
core_pull_wait: corepulls | pull_id:uuid org_id:uuid head_sha:code awaited:code since:time outdated_since:time
  offered_seconds:number
core_pull_overview: corepulls | org_id:uuid repos:codes set_by:uuid set_at:time size:number unsettled:json
core_pull_revert: corepulls | id:uuid org_id:uuid repo_id:uuid number:number by_number:number found_at:time
core_pull_stage: corepulls | id:uuid org_id:uuid repo_id:uuid number:number branch:clear state:code via:code
  reached_at:time reason:code release_number:number merge_sha:code carrier_sha:code branch_sha:code checked_at:time
core_pull_task: corepulls | id:uuid org_id:uuid repo_id:uuid number:number task_id:uuid session_id:uuid
  operation_id:uuid role:code source:code at:time pull_id:number
covered_cursor: coveredpulls | org_id:uuid seq:number unreadable_total:number pending_total:number unreadable:json
  pending:json
covered_pull: coveredpulls | id:uuid org_id:uuid repo_id:uuid number:number title:clear author:clear draft:flag
  labels:clear state:code base:clear head:clear head_sha:code created_at:time updated_at:time merged_at:time
  closed_at:time mergeable:code mergeable_current:flag ci:code rollup:code comments:number review1_result:code
  review1_head_sha:code review1_on_head:flag review2_result:code review2_head_sha:code review2_on_head:flag
  merge_ready:flag release:flag responsible_task:uuid changed_at:time read_at:time asked_at:time due_at:time
  platform:flag generation:number
covered_pull_shown: coveredpulls | pull_id:uuid org_id:uuid repo_id:uuid number:number counted:flag state:code
  rank:number blockers:codes next:code age_hours:number release:flag task_id:uuid wg_id:uuid person_id:uuid
  created_at:time changed_at:time wgs:uuids work:json outside:json stored_at:time merge_hold:clear
covered_repo: coveredpulls | id:uuid org_id:uuid full_name:code github_id:number private:flag archived:flag
  default_branch:clear state:code read_at:time read_error:code read_failure:code reconciled_at:time
  interval_seconds:number due_at:time first_seen_at:time incomplete_since:time
  only_created:flag archive_told_at:time name_taken_at:time
core_repo: corepulls | id:uuid org_id:uuid full_name:code alias:code github_id:number private:flag default_branch:clear
  listed_at:time unlisted_at:time read_at:time read_error:code open_issues:number reader:code reader_reset_at:time
  reconcile_seconds:number one_review_authors:clear read_failure:code read_failure_status:number
  read_failure_words:clear read_failure_at:time read_failure_remaining:number read_failure_reset_at:time
  coordinated:flag reconciled_at:time decision_revision:number ancestry_read_at:time ancestry_github_id:number
  ancestry_branch:clear ancestry_tip:code ancestry_doubt_at:time ancestry_void_at:time ancestry_cursor:number
  ancestry_cycle:number blocked:flag
core_review: corepulls | id:uuid org_id:uuid repo_id:uuid number:number comment_id:number run:number head_sha:code
  result:code defects:number author:clear at:time read_at:time model:word model_read:flag blocks_merge:flag
  record_id:uuid
core_run_check: corepulls | repo_id:uuid run_id:number org_id:uuid head_sha:code attempt:number name:clear
  check_run_id:number state:code conclusion:code posted_at:time tries:number next_at:time failure:code
core_skip: corelists | org_id:uuid repo_id:uuid path:clear line:number kind:code gone_at:time
core_skip_read: corelists | org_id:uuid repo_id:uuid branch:clear started_at:time head_sha:code markers:number
  read_at:time failed_at:time failure:code
cost_day: billing | org_id:uuid day:time source:code spread:flag quantity:numbers amount:numbers unpriced:number
cost_day_delta: billing | id:number org_id:uuid hour:time session_id:uuid task_id:uuid source:code model_id:word
  spread:flag quantity:number amount:number unpriced:number
cost_day_model: billing | org_id:uuid day:time model_id:word tokens:number value:number
cost_day_org: billing | org_id:uuid state:code cursor_day:time ready_at:time checked_at:time drifts:number
  drift_at:time
cost_day_session: billing | org_id:uuid day:time session_id:uuid tokens:number value:number
cost_day_task: billing | org_id:uuid day:time task_id:uuid amount_tokens:number amount_vcpu:number amount_memory:number
  amount_disk:number amount_mac:number amount_egress:number quantity_tokens:number quantity_vcpu:number
  quantity_memory:number quantity_disk:number quantity_mac:number quantity_egress:number quantity_held:number
  unpriced_vcpu:number unpriced_memory:number unpriced_disk:number unpriced_mac:number unpriced_egress:number
  amount_spread:number
cost_day_task_hours: billing | org_id:uuid day:time task_id:uuid amount:numbers
cost_day_task_model: billing | org_id:uuid day:time task_id:uuid model_id:word tokens:number value:number
cost_hour: billing | hour:time session_id:uuid task_id:uuid org_id:uuid wg_id:uuid source:code model_id:word
  price_id:number quantity:number value_micro_usd:number spread:flag
credit_origin: billing | org_id:uuid purchased_micro_usd:number other_micro_usd:number deficit_micro_usd:number
  deficit_runtime_micro_usd:number entry_n:number referral_earned_micro_usd:number referral_credited_micro_usd:number
  referral_day:time updated_at:time
deploy_attention: deploys | target_id:uuid user_id:uuid org_id:uuid wg_id:uuid request:code not_after:time since:time
deploy_entry: deploys | target_id:uuid seq:number id:uuid org_id:uuid wg_id:uuid kind:code request:code
  fingerprint:code not_after:time deployed:code by_user:uuid entry:json@ciphertext received_at:time
deploy_target: deploys | id:uuid org_id:uuid wg_id:uuid device_sig:clear device_kem:bytes reader_kem:bytes ask:uuids
  version:number epoch:number header_text:json ct:bytes@ciphertext sig:bytes created_by:uuid created_at:time
  updated_by:uuid updated_at:time retired_by:uuid retired_at:time refused_at:time ask_total:number
device_decision: metrics | id:uuid device_id:uuid device_kind:code field:code value:clear updated_at:time
  updated_by:uuid
device_decision_carry: metrics | device_id:uuid value:flag requested_at:time decided_at:time
device_vm_queue: metrics | device_id:uuid ts:time counts:json entries:json
direct_message: directmessages | id:uuid org_id:uuid sender_id:uuid author_id:uuid recipient_id:uuid reply_to:uuid
  thread_id:uuid created_at:time ct_bytes:number header:json ct:bytes@ciphertext sig:bytes read_at:time
early_stop_event: tasks | id:uuid case_id:uuid org_id:uuid wg_id:uuid task_id:uuid session_id:uuid event:code
  rule:number cause:code turn_at:time turn_seq:number reason:code answers:number device_id:uuid at:time turn:number
event_removed: events | scope_id:uuid scope_seq:number id:uuid org_id:uuid wg_id:uuid task_id:uuid session_id:uuid
  author_id:uuid kind:code ts:time size:number received_at:time reason:code removed_at:time
fleet_answer: metrics | id:number seq:number began_at:time wanted:flag built_at:time overview:bytes checks:clear
  marks:clear form:number pages:bytes pages_of:number moved:clear
gh_a38_review: webhooks | id:number repository_id:number number:number run:number head_sha:code outcome:code
  defects:number model:word blocks_merge:flag author_login:clear at:time ended:flag seq:number as_of:time
  written_at:time source:code owner:code
gh_check_run: webhooks | id:number repository_id:number head_sha:code name:clear suite_id:number app_id:number
  app_slug:code status:code conclusion:code fact_digest:bytes seq:number as_of:time written_at:time source:code
  owner:code
gh_comment: webhooks | id:number repository_id:number number:number target:code author_id:number author_login:clear
  created_at:time deleted:flag text_seq:number text_digest:bytes fact_digest:bytes seq:number as_of:time
  written_at:time source:code owner:code
gh_compare: webhooks | id:uuid subject:code cause:code fields:codes since:time
gh_count: webhooks | day:time outcome:code name:code count:number
gh_delivery_gap: webhooks | id:number hook:code delivery_id:code event:code action:code http_status:number reason:code
  delivered_at:time listed_at:time closed_at:time closed_by:code attempt_id:number asks:number asked_at:time
  ask_at:time ask_pending:flag repository_id:number
gh_hook_health: webhooks | hook:code kind:code created_at:time updated_at:time lease_until:time lease_holder:uuid
  compared_through:time compared_at:time swept_through:time walk_cursor:code walk_top_at:time walk_started_at:time
  walk_missing:number walk_floor:time walk_sweep:flag walk_accepted_at:time first_floor:time stored_seq:number
  listed_at:time error:code error_at:time budget_unknown:flag import_reason:code import_at:time import_since:time
  import_until:time import_before:time open_failed:number open_signature:number open_unstored:number accepted_at:time
  ask_hold_until:time ask_holds:number address_state:code address_at:time armed_through:time unlisted_until:time
  signing:json
gh_label: webhooks | id:number repository_id:number name:clear color:code deleted:flag fact_digest:bytes seq:number
  written_at:time source:code owner:code
gh_owner_map: webhooks | id:uuid owner:code org_id:uuid requested_by:uuid requested_at:time confirmed_by:uuid
  confirmed_at:time ended_by:uuid ended_at:time
gh_position: webhooks | name:code seq:number after_id:uuid moved_at:time rebuild_requested_at:time clearing:flag
  clear_table:code cleared_through:number replay_until:number checks_since:number checks_through:number
  checks_cleared:flag checks_rebuilds:number cleared_attempt:number cleared_owner:code
gh_pull: webhooks | id:number repository_id:number number:number state:code merged:flag draft:flag author_id:number
  author_login:clear head_ref:clear head_sha:code head_repository_id:number base_ref:clear base_sha:code
  label_ids:numbers labels:clear created_at:time closed_at:time merged_at:time merged_by:clear merge_sha:code
  auto_merge:flag declared_class:code declared_switches:codes text_seq:number text_digest:bytes fact_digest:bytes
  seq:number as_of:time written_at:time source:code owner:code
gh_pull_event: webhooks | id:uuid pull_id:number repository_id:number number:number action:code at:time actor_id:number
  actor_login:clear detail:clear seq:number written_at:time source:code owner:code
gh_redelivery: webhooks | id:number hook:code delivery_id:code attempt_id:number asked_at:time http_status:number
  outcome:code
gh_redelivery_budget: webhooks | identity:code hour_start:time this_hour:number last_hour:number updated_at:time
gh_repo: webhooks | id:number owner_id:number owner_login:code full_name:code private:flag fork:flag archived:flag
  default_ref:clear deleted:flag fact_digest:bytes seq:number as_of:time written_at:time source:code owner:code
gh_review: webhooks | id:number owner:code repository_id:number number:number author_id:number author_login:clear
  state:code commit_id:code fact_digest:bytes seq:number as_of:time written_at:time source:code edited:flag
gh_review_thread: webhooks | id:number owner:code repository_id:number number:number resolution:code seq:number
  written_at:time source:code
gh_status: webhooks | id:number repository_id:number sha:code context:clear state:code creator_login:clear seq:number
  as_of:time written_at:time source:code owner:code
gh_sync_reason: webhooks | id:uuid kind:code object_id:number repository_id:number cause:code detail:code seq:number
  opened_at:time closed_at:time closed_seq:number head_sha:code owner:code
gh_total: webhooks | figure:code label:code name:code count:number
gh_workflow_run: webhooks | id:number repository_id:number head_sha:code attempt:number workflow_file:clear
  check_suite_id:number status:code conclusion:code linked_numbers:numbers created_at:time fact_digest:bytes seq:number
  as_of:time written_at:time source:code owner:code event:code head_branch:clear head_repository_id:number
  linked_head_sha:code linked_base_sha:code workflow_name:clear
github_app_word: webhooks | device_id:uuid slug:code events:codes received_at:time
github_budget_count: metrics | identity:code resource:code minute:time rate_limit:number remaining_min:number
  counted_write:number counted_read:number counted_background:number held_write:number held_read:number
  held_background:number longest_write:number longest_read:number longest_background:number share_min:number
  limit_live:flag
github_budget_hour: metrics | identity:code resource:code hour:time rate_limit:number remaining_min:number
  counted_write:number counted_read:number counted_background:number held_write:number held_read:number
  held_background:number longest_write:number longest_read:number longest_background:number limit_live:flag
  share_min:number hub_share_min:number
github_budget_report: metrics | id:number device_id:uuid received_at:time budgets:json
github_budget_window: metrics | identity:code resource:code reset_at:time sessions:uuids
github_budget_word: metrics | device_id:uuid identity:code resource:code rate_limit:number remaining:number
  reset_at:time seen_at:time received_at:time
github_call_hour: metrics | identity:code resource:code hour:time kind:code endpoint:clear outcome:code calls:number
github_delivery: webhooks | seq:number delivery_id:code hook_id:uuid event:code action:code sent_at:time
  received_at:time epoch:number sealed:code@ciphertext
github_delivery_count: webhooks | day:time outcome:code reason:code count:number
github_delivery_raw: webhooks | seq:number delivery_id:code hook_id:uuid event:code action:code owner:code
  repository:code headers:clear body:bytes size:number digest:bytes received_at:time
github_delivery_relay: webhooks | id:number seq:number relayed_at:time
github_held_total: metrics | resource:code seconds:number start:time held:number
github_hook: webhooks | id:uuid owner:code secret:bytes created_at:time created_by:uuid retired_at:time kind:code
  app_id:number
github_hook_delivered: webhooks | hook_id:uuid deliveries:number last_received_at:time
ops_source: opssources | id:uuid kind:code name:code origin:code token_sha256:bytes created_by:uuid created_at:time
  retired_at:time log_store:flag interval_seconds:number
ops_report: opssources | source_id:uuid kind:code state:code colour:code value:clear measured_at:time received_at:time
  stale_at:time changed_at:time passed_tests:clear
github_hub_word: metrics | identity:code resource:code rate_limit:number remaining:number reset_at:time
  written_at:time
github_limit_change: metrics | identity:code resource:code at:time rate_limit:number
github_owner_word: webhooks | device_id:uuid owner:code open_changes:number received_at:time
github_quota_identity: metrics | resource:code identity:code last_hour:time
github_quota_order: metrics | resource:code generation:number digest:bytes kept_at:time confirmed_at:time
  replaced_at:time
github_quota_page: metrics | resource:code generation:number range_id:code sort:code page:number identities:codes
github_quota_phase: metrics | resource:code state:code ends_at:time
github_quota_row: metrics | resource:code identity:code app:code account:code rate_limit:number remaining:number
  free_percent:number reset_at:time
github_quota_scarcest: metrics | resource:code identity:code reset_at:time written_at:time rate_limit:number
  remaining:number free_percent:number usable:number live:number
github_quota_wait: metrics | identity:code resource:code lane:code waits:number longest_s:number first_at:time
  last_at:time
github_task_hour: metrics | identity:code resource:code hour:time task_id:uuid calls:number
guest_link: operations | id:uuid device_id:uuid vm_kind:code vm_id:code enroll_hash:bytes enroll_expires_at:time
  public_key:bytes created_at:time enrolled_at:time seen_at:time seq:number heard_at:time uptime_s:number
  jobs_running:number helper_ok:flag ended_at:time end_reason:code
host_bridge: operations | user_id:uuid agent_id:uuid enabled:flag switched_at:time seen_at:time
host_release: operations | user_id:uuid wg_id:uuid org_id:uuid enabled:flag set_at:time
host_request: operations | operation_id:uuid attempt:number type:code org_id:uuid wg_id:uuid task_id:uuid
  session_id:uuid device_id:uuid owner_id:uuid agent_id:uuid state:code outcome:code sealed:json@ciphertext
  created_at:time take_by:time taken_at:time finished_at:time
ops_item: metrics | key:code kind:code ref:code name:host state:code colour:code value:json measured_at:time
  stale_at:time changed_at:time rank:number
hub_start: metrics | id:uuid kind:code at:time version:code commit_sha:code clean:flag oom_kill:number
hub_wait: metrics | slot:number minute:time kind:code subject:code holder:clear holder_state:clear place:clear
  samples:number waiting:number waited_seconds:number held_seconds:number seen_at:time
installation_reach: corepulls | org_id:uuid repos:codes read_at:time failed_at:time read_only:codes
  writable:codes writes_at:time
issue_type: issuetypes | id:uuid org_id:uuid level:code icon:code color:code created_by:uuid created_at:time
  archived_at:time
launcher_order: operations | id:uuid device_id:uuid kind:code spec:clear boot:bytes state:code created_at:time
  expires_at:time ended_at:time fault:code tail:clear
launcher_report: operations | device_id:uuid received_at:time measured_at:time version:code uptime_s:number
  instances:clear images:clear capacity:clear health:clear running:clear evidence:clear evidence_at:time
log_query: prodlogs | operation_id:uuid attempt:number org_id:uuid wg_id:uuid task_id:uuid session_id:uuid
  owner_id:uuid triggered_by:uuid device_id:uuid logql:clear range_start:time range_end:time row_limit:number
  direction:code outcome:code entries:number started_at:time finished_at:time
logs_release: prodlogs | wg_id:uuid org_id:uuid enabled:flag set_by:uuid set_at:time
list_total: logs | list:code scope_id:uuid totals:json
list_total_due: logs | id:number list:code scope_id:uuid
mac_booking: operations | id:uuid org_id:uuid wg_id:uuid device_id:uuid operation_id:uuid booked_by:uuid state:code
  minimum_hours:number created_at:time started_at:time minimum_until:time ends_at:time ended_at:time ended_by:uuid
  minimum_charged:flag duration_minutes:number
mac_booking_holder: operations | id:uuid booking_id:uuid seq:number session_id:uuid task_id:uuid operation_id:uuid
  assigned_by:uuid assigned_at:time unassigned_at:time reason:code release_operation_id:uuid
mailbox_write: credentials | credential_id:uuid owner_id:uuid business:flag confirm:flag set_at:time
measuring_job: measuring | id:uuid org_id:uuid run_id:uuid kind:code state:code attempts:number cores:number
  left_devices:uuids left_placements:numbers left_starts:times lost_started_at:time
  seconds:number device_id:uuid reason:code placed_at:time ended_at:time losses:number refused:uuids refused_at:time
  refused_why:code claim:uuid started_at:time session_id:uuid waits_since:time
measuring_night: measuring | id:uuid org_id:uuid repo_id:uuid night:time waits:code reason:code closed_at:time
  left_at:time
measuring_row: measuring | org_id:uuid run_id:uuid list:code entry:clear job_id:uuid report:clear verdict:code at:time
  enter_job_id:uuid was:clear becomes:clear milliseconds:number
measuring_run: measuring | id:uuid org_id:uuid repo_id:uuid head:code night:time started_by:uuid state:code reason:code
  stopped_by:uuid commit_sha:code number:number created_at:time ended_at:time lists:codes beside:uuids
  beside_heads:codes follows_sha:code text_base:code text_sha:code open_text:clear text_again_at:time
  stands_since:time stands_at:time stands_why:code stands_failed:code stands_failed_at:time
measuring_setting: measuring | org_id:uuid task_id:uuid free_percent:number set_by:uuid set_at:time device_vms:number
  device_cores:number total_vms:number total_cores:number renew_hours:number given_up:clear given_up_at:time
measuring_source: measuring | org_id:uuid job_id:uuid placement:number wanted:flag asked_at:time links:clear
  fetched_at:time
merge_freeze: corepulls | org_id:uuid frozen:flag set_by:uuid set_at:time revision:number
merge_grant: corepulls | id:uuid org_id:uuid wg_id:uuid person_id:uuid repo:code base:clear release:flag until:time
  set_by:uuid set_at:time revoked_by:uuid revoked_at:time
merge_manager: corepulls | id:uuid org_id:uuid person_id:uuid set_by:uuid set_at:time ended_by:uuid ended_at:time
merge_obligation: corepulls | id:uuid org_id:uuid wg_id:uuid task_id:uuid epoch:number tag:code repo_id:uuid
  number:number opened_at:time
merge_obligation_open: corepulls | obligation_id:uuid wg_id:uuid epoch:number tag:code
merge_obligation_step: corepulls | obligation_id:uuid seq:number at:time kind:code source:code review1:code
  review2:code epoch:number tag:code number:number
merge_operation: corepulls | operation_id:uuid wg_id:uuid task_id:uuid actor_id:uuid repo:code number:number
  head_sha:code epoch:number tag:code answer:clear at:time
merge_request: corepulls | id:uuid org_id:uuid wg_id:uuid repo:code number:number base:clear head_sha:code
  actor_kind:code actor_id:uuid origin:code grant_id:uuid order_id:uuid policy_version:code idempotency_key:code
  state:code reason:code cancel_requested:flag attempts:number lease_until:time merge_sha:code created_at:time
  updated_at:time ended_at:time claim_id:uuid enqueued_at:time looked_at:time blockers:clear person_act:uuid
  owner_exempt:flag unconfirmed_at:time waits_for:uuid facts_since:time base_since:time
  review2_follows:flag written_at:time
merge_review: corepulls | wg_id:uuid epoch:number tag:code seq:number at:time review1:code review2:code
metric_latest: metrics | entity_kind:code entity_id:code ts:time device_id:uuid session_id:uuid state:code
  mem_used_bytes:number guest_mem_available_bytes:number mem_reserve_bytes:number load1:number
  mem_psi_some_avg60:number mem_psi_full_avg60:number
milestone: milestones | id:uuid org_id:uuid wg_id:uuid responsible_id:uuid target_day:time target_time:time
  target_zone:code due_at:time reached_at:time cancelled_at:time cancelled_by:uuid created_at:time created_by:uuid
  updated_at:time updated_by:uuid
milestone_item: milestones | id:uuid milestone_id:uuid org_id:uuid position:number created_at:time created_by:uuid
  done_at:time done_by:uuid ended_at:time ended_by:uuid
milestone_operation: milestones | operation_id:uuid milestone_id:uuid link_id:uuid created:flag state:code error:code
  reason:code at:time
milestone_pr: milestones | id:uuid milestone_id:uuid wg_id:uuid epoch:number tag:code task_id:uuid added_at:time
  added_by:uuid session_id:uuid ended_at:time ended_by:uuid state:code
milestone_pr_check: milestones | id:number milestone_id:uuid link_id:uuid marked_at:time
milestone_task: milestones | id:uuid milestone_id:uuid task_id:uuid added_at:time added_by:uuid session_id:uuid
  ended_at:time ended_by:uuid
milestone_transition: milestones | milestone_id:uuid seq:number state:code reasons:codes at:time cause:code
  notified:uuid
model_retry_due: tasks | owner_id:uuid written_at:time done_at:time writes:number after_at:time after_id:uuid
  raised_ids:uuids failures:number due_at:time kinds:json
model_wake: tasks | id:uuid wake_id:uuid org_id:uuid wg_id:uuid task_id:uuid session_id:uuid stop_seq:number event:code
  reason:code attempt:number first_at:time due_at:time device_id:uuid at:time
monitor: monitors | task_id:uuid org_id:uuid wg_id:uuid state:code reason:code interval_s:number wakes_per_hour:number
  daily_cost_cap_micro_usd:number check_version:number last_started_at:time last_ok_at:time last_reported_at:time
  last_hit_at:time last_error_code:code paused_by:uuid cap_since:time cost_day:time cost_base_micro_usd:number
  state_at:time created_at:time updated_at:time asked_at:time asked_event:uuid asked_session:uuid asked_ended_at:time
  asked_end_reason:code down_since:time down_restart:code down_ok_at:time
monitor_check: monitors | task_id:uuid version:number sealed:bytes@ciphertext sha256:code size:number
  set_by_session:uuid set_at:time
monitor_hit: monitors | id:uuid task_id:uuid digest:code fingerprint:code severity:code state:code opened_run:uuid
  changed_run:uuid cleared_run:uuid opened_at:time changed_at:time cleared_at:time acked:flag muted_until:time
  told_at:time told_wake:uuid
monitor_message: monitors | id:uuid task_id:uuid owner_id:uuid channel:code event:code text:clear session_id:uuid
  ordered_at:time outcome:code outcome_at:time outcome_by:uuid
monitor_notice: monitors | id:uuid task_id:uuid owner_id:uuid event:code ordered_at:time delivered_at:time
  delivered_by:uuid
monitor_run: monitors | id:uuid task_id:uuid session_id:uuid device_id:uuid check_version:number state:code
  error_code:code timeout_s:number ordered_at:time started_at:time ended_at:time reported_at:time operations:number
  hits:number woke:flag result_sealed:bytes@ciphertext state_sealed:bytes@ciphertext
monitor_tell: monitors | wake_id:uuid hit_id:uuid task_id:uuid before_at:time before_wake:uuid told_at:time
monitor_wake: monitors | id:uuid task_id:uuid run_id:uuid kind:code new_hits:number changed_hits:number
  cleared_hits:number ordered_at:time delivered_at:time delivered_by:uuid cancelled_at:time turn_session:uuid
  turn_ended_at:time turn_end_reason:code
moved_target_event: tasks | id:uuid case_id:uuid org_id:uuid wg_id:uuid task_id:uuid session_id:uuid event:code
  rule:number turn_at:time turn_seq:number reason:code answers:number heads:json device_id:uuid at:time
operation_count: operations | wg_id:uuid hours:number start:time type:code state:code error_code:code operations:number
operation_count_delta: operations | id:number wg_id:uuid hour:time type:code state:code error_code:code
  operations:number
orchestrator_claim: mainagents | user_id:uuid holder_agent:uuid holder_name:code since:time expires_at:time way:code
  ended_at:time
orchestrator_lead: mainagents | user_id:uuid target:word task_id:uuid repo:code number:number holder_agent:uuid
  holder_name:code since:time until:time way:code ended_at:time
orchestrator_passes: mainagents | user_id:uuid paused_at:time not_before:time pass_id:uuid cause:code ordered_at:time
  event_tasks:uuids event_kinds:codes led_tasks:uuids last_pass:uuid last_cause:code last_at:time last_session:uuid
orchestrator_watch: mainagents | user_id:uuid task_id:uuid since:time ended_at:time event:code event_at:time
org_access_totals: logs | org_id:uuid requested_at:time counted_at:time accounts:number admins:number passkeys:number
  removed_passkeys:number agents:number inactive_agents:number sessions:number org_devices:number
  platform_devices:number run_at:time run_after:uuid run_counts:json
org_current_name: logs | org_id:uuid unique_name:code set_by:uuid set_at:time
core_pull_merge_release: corepulls | repo_id:uuid number:number org_id:uuid released:flag set_by:uuid set_at:time
  pull_node_id:code
task_merge_release: corepulls | task_id:uuid org_id:uuid released:flag set_by:uuid set_at:time
org_merge_owner: corepulls | org_id:uuid person_id:uuid set_by:uuid set_at:time ended_at:time
org_release_branches: logs | org_id:uuid branches:codes set_by:uuid set_at:time
org_rotation_record: credentials | org_id:uuid user_id:uuid rotation_id:uuid credential_id:uuid kind:code
  version:number epoch:number header_text:json ct:bytes@ciphertext sig:bytes author_key:bytes created_at:time
org_task_handling: tasks | org_id:uuid orchestrator_model:word executor_model:word session_model:word
  default_handling:code set_by:uuid set_at:time default_modes:codes
org_unique_name: logs | name:code org_id:uuid set_by:uuid set_at:time
platform_cred_wrap: platformkey | user_id:uuid cred_epoch:number platform_epoch:number wrap:bytes@ciphertext
  wrapped_by:uuid sig:bytes created_at:time
platform_key: platformkey | epoch:number kem:bytes seq:number sig:bytes created_at:time
platform_key_wrap: platformkey | epoch:number device_id:uuid wrap:bytes@ciphertext wrapped_by:uuid sig:bytes
  created_at:time
pr_fix: conflictfix | id:uuid pull_id:uuid org_id:uuid task_id:uuid head_sha:code base_sha:code base_ref:clear
  state:code reason:code priority:number text:clear session_id:uuid started_session_id:uuid error_code:code
  ordered_at:time handed_at:time taken_at:time ended_at:time cleared_at:time notified_at:time checked_at:time
  settled_at:time
pr_fix_setting: conflictfix | pull_id:uuid org_id:uuid setting:code set_by:uuid set_at:time
pr_fix_state: conflictfix | pull_id:uuid org_id:uuid version:number decided_at:time
pr_link_auto_merge: corepulls | wg_id:uuid epoch:number tag:code setting:code conditions:json set_by:uuid set_at:time
  repo_id:uuid number:number
pr_link_outcome_booking: contexts | wg_id:uuid epoch:number tag:code outcome:code outcome_at:time booked_at:time
pr_link_outcome_compare: contexts | wg_id:uuid epoch:number tag:code task_id:uuid kind:code covered:flag
  left_reason:code hub_outcome:code hub_at:time booked_outcome:code booked_at:time booked_seen_at:time
  hub_changed_at:time hub_since:time kind_since:time changed_at:time
pr_link_outcome_compare_cycle: contexts | job:code started_at:time completed_at:time
pr_link_outcome_compare_day: contexts | day:time kind:code changes:number
pr_link_outcome_report_day: contexts | day:time kind:code items:number
pr_task_part: contexts | wg_id:uuid epoch:number tag:code task_id:uuid at:time
pr_part_total: contexts | wg_id:uuid epoch:number tag:code tasks:number
pr_link_state: contexts | wg_id:uuid epoch:number tag:code state:code reason:code counted:flag person_id:uuid
  opened_at:time age_hours:number kept:code untold:flag auto:code rank:number obligated:flag stale:flag repo_id:uuid
  number:number shown:clear opened_known:flag task_id:uuid watcher_id:uuid
pr_link_figure: contexts | wg_id:uuid person_id:uuid age_hours:number figure:code links:number
pr_link_task_total: contexts | task_id:uuid links:number
pr_link_pull: corepulls | wg_id:uuid epoch:number tag:code org_id:uuid repo:code number:number source:code
  named_by:uuid named_at:time state:code github_at:time read_at:time read_error:code tried_at:time read_reset_at:time
  claim_id:uuid
pull_finding: corepulls | record_id:uuid position:number org_id:uuid class:code harm:code todo_id:uuid
pull_person_wait: corepulls | pull_id:uuid org_id:uuid login:clear set_at:time ended_at:time ended_by:uuid
pull_record: corepulls | id:uuid org_id:uuid wg_id:uuid repo_id:uuid number:number kind:code head_sha:code
  session_id:uuid task_id:uuid at:time run:number passes:number models:words blockers:number todos:number hints:number
  base_sha:code ran_at:time runner_version:number ci_private:flag ci_omitted:code ci_jobs:clear ci_outcomes:codes
  ci_exits:numbers ci_durations_ms:numbers ci_timeouts_ms:numbers ci_digests:codes codes:codes login:clear
  release_type:code release_outcome:code release_findings:number release_base:clear visual_base_sha:code
  visual_result:code visual_defects:number visual_files:number visual_digest:code pull_id:uuid automerge_class:code
  carried_from:uuid carried_head:code carried_proof:code
pull_record_comparison: corepulls | org_id:uuid repo_id:uuid pull_id:uuid number:number head_sha:code run:number
  reviewed_head:code record_id:uuid proof:code reason:code old_base:code new_base:code at:time kept_base:code
pull_record_pull: outsidepulls | id:uuid org_id:uuid wg_id:uuid repo:code number:number head_sha:code task_id:uuid
  head_at:time open_blockers:number todos_left:number created_at:time updated_at:time state:code facts:clear
  read_at:time ready_head:code ready_operation:uuid ready_actor:number ready_at:time ready_outcome:code light_head:code
  light_at:time light_outcome:code read_due_at:time merge_head:code merge_base:clear merge_facts:clear
  merge_failure:code merge_built_at:time merge_asked:code head_read_at:time head_seen_at:time
  head_confirmed_at:time head_moved_at:time left_read_at:time registered_at:time noted_by:uuid
  head_observed:code head_observed_at:time hold:code hold_at:time hold_by:code merge_by:code refused_by:code
  hold_moved_at:time by_person:flag
pull_record_wait: corepulls | operation_id:uuid org_id:uuid first_at:time
push_key: notifications | id:number private_key:bytes public_key:bytes created_at:time
push_subscription: notifications | id:uuid user_id:uuid endpoint:clear service:code p256dh:bytes auth:bytes lang:code
  created_at:time updated_at:time last_used_at:time
referral: billing | org_id:uuid referrer_org_id:uuid invite_id:code since:time created_at:time
referral_earning: billing | org_id:uuid invite_id:code day:time earning_micro_usd:number sources:number
  booked_entry_n:number booked_at:time updated_at:time
referral_paid: billing | org_id:uuid entry_n:number earning_micro_usd:number at:time
relay_grant: operations | grant_id:uuid session_id:uuid executor_id:uuid boot_key:bytes sealed:bytes@ciphertext
  created_at:time
relay_key: operations | id:number session_id:uuid device_id:uuid boot_key:bytes reported_at:time
release_approval: deploys | id:uuid release_id:uuid org_id:uuid wg_id:uuid person_id:uuid credential_id:bytes
  fingerprint:code signature:clear at:time
release_approval_again: deploys | id:uuid release_id:uuid org_id:uuid wg_id:uuid person_id:uuid credential_id:bytes
  fingerprint:code signature:clear at:time
release_exception: deploys | id:uuid approval_id:uuid release_id:uuid org_id:uuid wg_id:uuid person_id:uuid
  number:number head:code checks:clear role:code rules_read_at:time at:time
release_fact: deploys | org_id:uuid number:number head_sha:code main_sha:code merge_sha:code parent_base:code
  parent_head:code tree:code read_at:time read_error:code error_at:time approved_by:numbers approved_no_access:numbers
release_gesture: deploys | fingerprint:code gesture:bytes approval_id:uuid org_id:uuid wg_id:uuid at:time parsed:flag
release_overview: deploys | org_id:uuid number:number head_sha:code base_sha:code contained:numbers
  contained_total:number migrations:clear switches:codes read_at:time read_error:code error_at:time required:clear
  rules_read_at:time rules_error:code rules_error_at:time
release_request: deploys | id:uuid request_id:code org_id:uuid wg_id:uuid number:number base:code head:code tree:code
  target:uuid seq:number text:clear proposal_sig:clear issued:time not_after:time state:code reason:code
  merge_request_id:uuid created_by:uuid created_at:time updated_at:time merge_owner:flag
release_review: deploys | release_id:uuid org_id:uuid wg_id:uuid request_id:uuid merge_request_id:uuid person_id:uuid
  device_id:uuid outcome:code outcome_at:time written_at:time writes:number created_at:time
person_act: corepulls | id:uuid request_id:uuid org_id:uuid person_id:uuid account_id:number act:code repo:clear
  number:number base:clear head_sha:code method:code node_id:code run_id:number workflow:clear branch:clear
  passed_over:clear role:code role_read_at:time release_id:uuid created_at:time written_at:time outcome:code
  outcome_at:time failed_only:flag state:code passed_over_total:number agent_id:uuid
person_pull: corepulls | person_id:uuid org_id:uuid repo:clear number:number asked_at:time read_at:time outcome:code
  account_id:number role:code state:code draft:flag base:clear head:clear head_sha:code node_id:code conflict:flag
  word:code author_id:number waiting:flag stale:flag frozen:flag methods:codes method:code acts:json
  ruled:codes working_base:clear
github_account: corepulls | user_id:uuid account_id:number named_at:time confirmed_at:time proven_account:number
  proof_account:number proof_record:uuid proof_sig:bytes
github_right: corepulls | repo_id:uuid account_id:number org_id:uuid role:code read_at:time expired_at:time
rules_release: corepulls | id:uuid org_id:uuid repo_id:uuid number:number head_sha:code person_id:uuid
  account_id:number role_read_at:time agent_id:uuid session_id:uuid released_at:time
release_own: corepulls | wg_id:uuid number:number org_id:uuid offer:json changed_at:time
  conditions_total:number
release_todos_due: deploys | repo_id:uuid org_id:uuid requested_at:time counted_at:time requests:number
repo_change: overview | id:uuid org_id:uuid watch_id:uuid at:time kind:code tag:code item_id:uuid ref:code
  from_value:code to_value:code
repo_item: overview | id:uuid org_id:uuid watch_id:uuid tag:code at:time state:code class:code draft:flag release:flag
  counted:flag ci:code mergeable:code review:code epoch:number sealed:code@ciphertext fp:code links:json
  superseded_at:time
repo_snapshot: overview | id:uuid org_id:uuid watch_id:uuid at:time private:flag open_issues:number ci_develop:code
  ci_staging:code ci_main:code superseded_at:time
repo_watch: overview | id:uuid org_id:uuid wg_id:uuid epoch:number sealed:code@ciphertext added_by:uuid added_at:time
  removed_by:uuid removed_at:time read_at:time read_error:code read_by:uuid
report_cursor: tasks | id:number seq:number stepped_at:time reached_at:time reset_at:time
report_scope_wg: tasks | scope_id:uuid wg_id:uuid
report_sprint: tasks | sprint_id:uuid wg_id:uuid committed_tasks:number committed_points:number
  committed_seconds:number completed_tasks:number completed_points:number completed_seconds:number
report_sprint_series: tasks | sprint_id:uuid wg_id:uuid bucket:time tasks:number points:number seconds:number
  done_tasks:number done_points:number done_seconds:number logged_seconds:number
report_task: tasks | task_id:uuid wg_id:uuid topic_id:uuid category:code status_id:uuid sprint_id:uuid points:number
  estimate_seconds:number remaining_seconds:number seq:number
report_topic: tasks | topic_id:uuid wg_id:uuid bucket:time created:number resolved:number flow:json
report_worklog: tasks | worklog_id:uuid sprint_id:uuid wg_id:uuid
request_binding: operations | request_id:uuid credential_id:uuid
request_picture: operations | request_id:uuid frame:number after_seq:number envelope:json@ciphertext received_at:time
sign_in_place: operations | device_id:uuid id:uuid kind:code since:time admitted_at:time place:number seen_at:time
resolution: workflows | id:uuid org_id:uuid position:number created_by:uuid created_at:time archived_at:time
review2_fallback: tasks | id:uuid task_id:uuid program:code preferred:code model:code reason:code operation_id:uuid
  created_at:time
review_claim: corepulls | operation_id:uuid wg_id:uuid epoch:number tag:code head:code run:code defects:number
  blocks_merge:flag created_at:time released_at:time model:word model_read:flag
row_history: audit | id:uuid table_name:code op:code row_key:clear old_values:clear sel_kind:code sel_id:uuid
  changed_at:time xact:number
run_placement: operations | id:uuid work_start:number operation_id:uuid session_id:uuid task_id:uuid source:uuid
  target:uuid cpus:number memory_mib:number disk_mib:number state:code reason:code start_nonce:code outcome:code
  created_at:time expires_at:time accepted_at:time started_at:time ended_at:time
run_relay_ask: operations | operation_id:uuid session_id:uuid models:words max_tokens:number created_at:time
run_relay_grant: operations | placement_id:uuid grant_id:uuid session_id:uuid executor_id:uuid sealed:bytes@ciphertext
  created_at:time
run_relay_key: operations | placement_id:uuid session_id:uuid run_key:bytes reported_at:time
session_combination: tasks | session_id:uuid agent_program:code provider_family:code access_kind:code model_id:word
  created_at:time
session_figure: metrics | session_id:uuid wg_id:uuid task_id:uuid started_at:time requests:number input_tokens:number
  output_tokens:number cache_read_tokens:number cache_write_tokens:number cost_micro_usd:number
  charged_micro_usd:number ended_ms:number operations:number failed_operations:number
session_figure_delta: metrics | id:number session_id:uuid requests:number input_tokens:number output_tokens:number
  cache_read_tokens:number cache_write_tokens:number cost_micro_usd:number charged_micro_usd:number ended_ms:number
  operations:number failed_operations:number
task_figure: metrics | task_id:uuid wg_id:uuid tokens:number value_micro_usd:number core_ms:number
  memory_peak_bytes:number runtime_ms:number equivalent_micro_usd:number
model_name: tasks | model_id:word label:clear
org_model_list: tasks | org_id:uuid user_id:uuid listed:json due_at:time computed_at:time access_keys:json
  joined_seq:number failed_at:time
org_model_list_alive: tasks | only_row:flag since:time alive_at:time
session_open_count: tasks | wg_id:uuid vm_id:code sessions:number
session_open_delta: tasks | id:number wg_id:uuid vm_id:code sessions:number
step_confirmation: auth | id:uuid user_id:uuid agent_id:uuid method:code route:clear target:clear request_sha256:bytes
  fields:json created_at:time expires_at:time decided_at:time outcome:code proven_by:code used_at:time act:json
  envelope:json proven_agent:uuid proof_id:uuid
agent_proof: auth | id:uuid agent_id:uuid user_id:uuid act:code target:clear content_sha256:bytes challenge:bytes
  created_at:time expires_at:time signed_at:time signature:code acted_at:time voided_at:time
agent_passkey: auth | credential_id:bytes agent_id:uuid user_id:uuid public_key:bytes sign_count:number
  created_at:time last_used_at:time removed_at:time
agent_passkey_session: auth | key_id:code agent_id:uuid user_id:uuid credential_id:bytes public_key:bytes
  statement:lines created_at:time expires_at:time ended_at:time
bundle_stage: auth | id:uuid user_id:uuid slot:code ct:bytes@ciphertext agent_id:uuid created_at:time closed_at:time
  outcome:code
subscription_address: credentials | id:number record_id:uuid org_id:uuid epoch:number sealed:code@ciphertext
  reason:code author_id:uuid written_at:time record_version:number
subscription_address_head: credentials | record_id:uuid org_id:uuid history_id:number epoch:number
  sealed:code@ciphertext reason:code record_version:number written_at:time
subscription_tier_assignment: billing | org_id:uuid credential_id:uuid set_at:time tier:code set_by:uuid
subscription_tier_price: billing | org_id:uuid tier:code valid_from:time monthly_price_micro_usd:number set_by:uuid
subscription_transfer: credentials | id:uuid org_id:uuid started_by:uuid direction:code filter:clear items:number
  done:number failed:number created_at:time updated_at:time
subscription_transfer_item: credentials | transfer_id:uuid credential_id:uuid from_owner:uuid to_owner:uuid state:code
  reason:code updated_at:time further:flag done_seq:number further_kind:code
subscription_usage_hour: metrics | credential_id:uuid hour:time user_id:uuid session_id:uuid last_slot:time
  requests:number input_tokens:number output_tokens:number cache_read_tokens:number cache_write_tokens:number
subscription_usage_hour_fill: metrics | id:number filled_from:time filled_to:time
task_combination: tasks | task_id:uuid agent_program:code provider_family:code access_kind:code created_at:time
  by_hub:flag access_key:code model_by_default:flag
task_count: tasks | wg_id:uuid state:code status:code urgency:code category:code reason:code tasks:number
task_count_by: tasks | wg_id:uuid dim:code value:code state:code status:code urgency:code category:code reason:code
  tasks:number
task_count_by_closed: tasks | wg_id:uuid dim:code value:code slot:time state:code status:code urgency:code tasks:number
task_count_closed: tasks | wg_id:uuid slot:time state:code status:code urgency:code tasks:number
task_count_job: tasks | id:number watermark:number round_xmin:number round_cursor:uuid rounds:number step_at:time
  attempts:number failed_at:time error:code cluster:number by_stale:flag fold_run:number round_xmax:number
task_count_key: tasks | task_id:uuid wg_id:uuid generation:number state:code status:code urgency:code category:code
  reason:code slot:time owner_id:uuid assignee_id:uuid topic_id:uuid
task_count_wg: tasks | wg_id:uuid state:code generation:number cursor_at:time cursor_id:uuid since_xmin:number
  built:number started_at:time ready_at:time checked_at:time drifts:number drift_at:time catch_xmin:number
  catch_cursor:uuid zero_cursor:codes by_generation:number catch_rounds:number catch_xmax:number
task_key: issuetypes | topic_id:uuid number:number task_id:uuid org_id:uuid assigned_at:time ended_at:time
task_supervision: tasks | id:uuid org_id:uuid task_id:uuid session_id:uuid event:code key:code person_at:time
  heads:json wake_id:uuid reason:code at:time
task_todo_item: tasks | id:uuid org_id:uuid wg_id:uuid task_id:uuid position:number origin:code record_id:uuid
  record_position:number repo_id:uuid number:number session_id:uuid created_by:uuid created_at:time state:code
  state_at:time done_repo_id:uuid done_number:number done_head_sha:code done_session_id:uuid done_by:uuid
  dropped_by:uuid pull_id:uuid done_pull_id:uuid text_event_id:uuid
test_vm: operations | vm_id:code session_id:uuid purpose:code device_id:uuid cpus:number first_seen_at:time
  recorded_at:time
topic_key_counter: issuetypes | topic_id:uuid org_id:uuid last:number adopted:number started_by:uuid started_at:time
topic_move: workflows | topic_id:uuid org_id:uuid statuses:uuids requested_by:uuid requested_at:time state:code
  attempts:number next_at:time finished_at:time reason:code moved:number generation:number cursor_status:uuid
  cursor:uuid skipped:uuids swept:uuid noted_at:time
topic_move_scan: workflows | id:number org_id:uuid topic_id:uuid at:time round_at:time settled_at:time failures:number
  passed_over:flag
topic_type: issuetypes | id:uuid topic_id:uuid org_id:uuid issue_type:code type_id:uuid position:number hidden_at:time
topic_type_list: issuetypes | topic_id:uuid org_id:uuid version:number xact:number
topic_workflow: workflows | topic_id:uuid org_id:uuid workflow_id:uuid mapping:json updated_by:uuid updated_at:time
unheld_cost_hour: billing | hour:time device_id:uuid bearer_kind:code bearer_id:code org_id:uuid wg_id:uuid vm_id:code
  vm_kind:code vm_class:code resource:code price_id:number quantity:number
urgency_figure: tasks | org_id:uuid variant:code free_percent:number measured_at:time computed_at:time
urgency_hold: tasks | id:uuid session_id:uuid task_id:uuid org_id:uuid urgency:code threshold:number variant:code
  free_percent:number measured_at:time held_at:time released_at:time release_cause:code release_percent:number
vault_item: vault | id:uuid scope:code scope_id:uuid org_id:uuid kind:code version:number epoch:number header_text:json
  ct:bytes@ciphertext sig:bytes expires_at:time policy_wgs:json policy_tasks:json policy_tools:json policy_set_at:time
  policy_set_by:uuid created_at:time created_by:uuid updated_at:time updated_by:uuid revoked_at:time revoked_by:uuid
  vm_task_id:uuid vm_until:time vm_set_at:time vm_set_by:uuid vm_confirm:flag vm_sessions:uuids send_confirm_by:uuid
vault_send: vault | operation_id:uuid item_id:uuid org_id:uuid wg_id:uuid task_id:uuid session_id:uuid asked_at:time
  confirm_by:uuid until:time allow:flag decided_at:time subject:code mailbox_id:uuid subject_id:uuid
vm_image: operations | sha256:code kind:code size_bytes:number build_id:uuid source_commit:code executor_id:uuid
  ordinal:number published_at:time retired_at:time
vm_image_build: operations | id:uuid kind:code source_commit:code task_id:uuid cpus:number timeout_seconds:number
  max_bytes:number state:code reason:code device_id:uuid executor_id:uuid placements:number sha256:code
  size_bytes:number created_at:time placed_at:time ended_at:time checked_at:time ordinal:number disk_mib:number
  started_at:time memory_mib:number refused:uuids refused_at:times
vm_image_executor: operations | executor_id:uuid verified_at:time
wg_agent_default: tasks | wg_id:uuid org_id:uuid agent_program:code provider_family:code access_kind:code model_id:word
  set_by:uuid set_at:time
wg_hub_leads: modes | wg_id:uuid org_id:uuid enabled:flag set_by:uuid set_at:time
wg_merge_constraints: corepulls | wg_id:uuid org_id:uuid scope_seq:number event_id:uuid passed_verdicts:number
  verdict_profile:code checks_green:flag github_approvals:number separate_duties:flag protected_branches:clear
  published_kind:code published_by:uuid published_at:time disputed_at:time
wg_merge_constraints_state: corepulls | wg_id:uuid state:code newest_seq:number since:time told_seq:number
  held_since:time newest_ts:time newest_id:uuid held_id:uuid
work_placement: operations | id:uuid work_start:number session_id:uuid task_id:uuid source:uuid target:uuid cpus:number
  memory_mib:number disk_mib:number state:code reason:code created_at:time expires_at:time accepted_at:time
  started_at:time ended_at:time missing_since:time kept_until:time resumed_at:time scope:code
work_start: operations | seq:number session_id:uuid caller:uuid ticket:code cpus:number memory_mib:number kind:code
  created_at:time expires_at:time retry_at:time target:uuid closed_at:time disk_mib:number reason:code yield_pool:flag
  operation_id:uuid granted_at:time room_elsewhere:flag rollout_at:time vault_items:uuids held:json wg_id:uuid
  task_id:uuid page_key:uuid
workflow: workflows | id:uuid org_id:uuid version:number created_by:uuid created_at:time archived_at:time
  archived_by:uuid
workflow_run_outside: corepulls | id:uuid org_id:uuid repo:code workflow:code branch:clear head_sha:code run_id:number
  run_attempt:number failed_only:flag actor_id:uuid agent_id:uuid idempotency_key:code state:code reason:code
  created_at:time claimed_at:time ended_at:time
workflow_run_request: corepulls | id:uuid org_id:uuid repo:code action:code workflow:code branch:clear number:number
  head_sha:code heavy:flag run_id:number run_attempt:number failed_only:flag made_run_id:number actor_id:uuid
  agent_id:uuid lead_agent:uuid lead_name:code idempotency_key:code state:code reason:code created_at:time
  claimed_at:time ended_at:time red_cause_id:uuid
workflow_status: workflows | id:uuid workflow_id:uuid org_id:uuid category:code position:number category_default:flag
  archived_at:time archived_by:uuid move_to:uuid archive_noted_at:time
workflow_transition: workflows | id:uuid workflow_id:uuid org_id:uuid from_status_id:uuid to_status_id:uuid
  conditions:json position:number archived_at:time
workvm_assignment: operations | vm_id:code session_id:uuid device_id:uuid ts:time role:code image:clear executing:flag
  check_id:code check_name:clear head_sha:code
attachment_chunk_removed: attachments | removed_seq:number removed_at:time object_id:uuid chunk_index:number
  ct:bytes@ciphertext sha256:bytes
attachment_object_removed: attachments | removed_seq:number removed_at:time id:uuid@ids org_id:uuid@ids wg_id:uuid@ids
  author_id:uuid@ids state:code chunks:number size:number digest:code created_at:time updated_at:time completed_at:time
context_chunk_removed: contexts | removed_seq:number removed_at:time object_id:uuid chunk_index:number
  ct:bytes@ciphertext sha256:bytes
context_object_removed: contexts | removed_seq:number removed_at:time id:uuid@ids org_id:uuid@ids wg_id:uuid@ids
  task_id:uuid@ids session_id:uuid@ids author_id:uuid@ids state:code chunks:number size:number epoch:number digest:code
  manifest_text:json sig:bytes created_at:time updated_at:time completed_at:time kind:code released_at:time
metric_rollup_removed: metrics | removed_seq:number removed_at:time entity_kind:code entity_id:code ts:time
  device_id:uuid samples:number cpu_ratio_avg:number cpu_ratio_max:number mem_used_bytes_avg:number
  mem_used_bytes_max:number mem_limit_bytes_avg:number mem_limit_bytes_max:number disk_used_bytes_avg:number
  disk_used_bytes_max:number disk_limit_bytes_avg:number disk_limit_bytes_max:number free_vm_slots_avg:number
  free_vm_slots_max:number free_mem_bytes_avg:number free_mem_bytes_max:number net_rx_bytes:number net_tx_bytes:number
  uptime_seconds:number reachable:flag state:code cpu_busy_ratio_avg:number cpu_busy_ratio_max:number
  cpu_job_busy_ratio_avg:number cpu_job_busy_ratio_max:number cpu_psi_some_avg10_avg:number
  cpu_psi_some_avg10_max:number load1_avg:number load1_max:number cpu_psi_some_total_usec:number
  guest_mem_total_bytes_avg:number guest_mem_total_bytes_max:number guest_mem_available_bytes_avg:number
  guest_mem_available_bytes_max:number swap_total_bytes_avg:number swap_total_bytes_max:number
  mem_psi_some_avg10_avg:number mem_psi_some_avg10_max:number mem_psi_full_avg10_avg:number
  mem_psi_full_avg10_max:number mem_psi_some_avg60_avg:number mem_psi_some_avg60_max:number
  mem_psi_full_avg60_avg:number mem_psi_full_avg60_max:number oom_kills:number received_through:time
  guest_root_used_bytes_max:number guest_root_avail_bytes_min:number guest_task_used_bytes_max:number
  guest_task_avail_bytes_min:number guest_root_inodes_free_min:number guest_task_inodes_free_min:number
  disk_avail_bytes_min:number host_work_avail_bytes_min:number disk_probed:number disk_missing:number
metric_sample_removed: metrics | removed_seq:number removed_at:time entity_kind:code entity_id:code ts:time
  device_id:uuid cpu_ratio:number mem_used_bytes:number mem_limit_bytes:number disk_used_bytes:number
  disk_limit_bytes:number net_rx_bytes:number net_tx_bytes:number uptime_seconds:number reachable:flag state:code
  free_vm_slots:number free_mem_bytes:number received_at:time session_id:uuid cpus:number guest_mem_total_bytes:number
  guest_mem_available_bytes:number mem_reserve_bytes:number swap_total_bytes:number mem_psi_some_avg10:number
  mem_psi_some_avg60:number mem_psi_full_avg10:number mem_psi_full_avg60:number oom_kills:number mem_state:code
  mem_alarms:codes cpu_busy_ratio:number cpu_job_busy_ratio:number cpu_psi_some_avg10:number
  cpu_psi_some_total_usec:number load1:number cpu_probe:code disk_host_probe:code disk_guest_probe:code
  disk_avail_bytes:number host_work_total_bytes:number host_work_used_bytes:number host_work_avail_bytes:number
  guest_root_total_bytes:number guest_root_used_bytes:number guest_root_avail_bytes:number
  guest_root_inodes_free:number guest_task_total_bytes:number guest_task_used_bytes:number
  guest_task_avail_bytes:number guest_task_inodes_free:number
outbox_receipt_removed: events | removed_seq:number removed_at:time device_id:uuid origin_seq:number item_kind:code
  item_sha256:bytes status:code error:code received_at:time
request_nonce_removed: auth | removed_seq:number removed_at:time key_id:code nonce:code seen_at:time owner_kind:code
  owner_id:uuid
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
    """SQL condition: a value of `entry` does not match the pattern of its content type."""
    col, pattern = _quote(entry.column), PATTERNS[entry.content]
    if entry.content in ("code", "word"):
        return f"{col} !~ '{pattern}'"
    if entry.content in ("codes", "words"):
        return f"EXISTS (SELECT 1 FROM unnest({col}) AS v(x) WHERE x !~ '{pattern}')"
    if entry.content == "lines":
        return f"EXISTS (SELECT 1 FROM regexp_split_to_table({col}, E'\\n') AS v(x) WHERE x !~ '{pattern}')"
    strings = f"jsonb_path_query({col}::jsonb, 'strict $.**') AS v(x) WHERE jsonb_typeof(x) = 'string'"
    keys = f"jsonb_path_query({col}::jsonb, 'strict $.** ? (@.type() == \"object\").keyvalue().key') AS k(x)"
    return (
        f"(EXISTS (SELECT 1 FROM {strings} AND x #>> '{{}}' !~ '{pattern}') "
        f"OR EXISTS (SELECT 1 FROM {keys} WHERE x #>> '{{}}' !~ '{pattern}'))"
    )


def values_sql(columns: Iterable[Column]) -> str | None:
    """One query over every checked column: `table`, `column`, `bad` (rows with a value its content type refuses:
    a string or, in JSON, a string or an object key). No value is returned (the report goes into the artefacts).
    None when there is nothing to check."""
    parts = []
    for entry in columns:
        if entry.content not in PATTERNS:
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
        row["values_checked"] = entry.content in PATTERNS
        if found is not None and int(found["bad"]):
            row["bad"] = int(found["bad"])
            problems.append(f"{key[0]}.{key[1]}: {found['bad']} value(s) its content type refuses")
        rows.append(row)
    for key in sorted(set(MAP) - seen):
        problems.append(f"{key[0]}.{key[1]}: mapped but not in the schema")
    categories = sorted({str(row["category"]) for row in rows if row["category"]})
    return {"columns": rows, "categories": {name: CATEGORIES[name] for name in categories}, "problems": problems}
