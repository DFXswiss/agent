# 02 Data model: hub, runner store, guest journal, event log, migrations

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#02-data-model) (DOC-01).

Status: binding. Column types are PostgreSQL unless stated. All timestamps `timestamptz` (UTC). All IDs
`uuid` (UUIDv7) unless stated. `bytea` holds raw bytes (APIs carry them as b64u). Names in this document are
the names in code; renaming requires an ADR.

## 1. Principles

1. The hub stores **ciphertext + the metadata of `04-crypto.md` §7** – nothing else. A column that would hold
   confidential plaintext is a defect.
2. **Append-only** tables carry the trigger `hub.refuse_change()` (pattern of `agent_core/record/migrate.py`):
   `BEFORE UPDATE OR DELETE … FOR EACH ROW` and `BEFORE TRUNCATE … FOR EACH STATEMENT`, `ENABLE ALWAYS`.
   Marked **[AO]** below. **One exception** (HOT-37, [ADR-111](../adr/111-bounded-hub-storage.md) §2, hub migration
   0051): a `hub.event` row of kind `session.terminal` may be deleted, only through the owner's function
   `hub.prune_terminal` (`SECURITY DEFINER`, which alone sets the transaction-local switch the trigger lets through),
   and the delete is accounted for in `event_pruned` in the same statement. Prepared the same way, run only by
   `storage-cleanup --phase browser`: a row of kind `browser.action` through `hub.prune_browser`. Every other UPDATE, DELETE or TRUNCATE of an [AO] row is
   refused.
3. **Projections** (derived from the membership log, platform log and events) are updated in the same
   transaction as the appended source row and can be rebuilt with `agent-hub rebuild-projections`
   (test: rebuild equals incremental state). Marked **[P]**.
4. Roles: owner (migrations only, `AGENT_HUB_OWNER_DATABASE`), writer (the hub, `AGENT_HUB_DATABASE`).
   PUBLIC is revoked. Writer gets `SELECT, INSERT` on [AO] tables and `SELECT, INSERT, UPDATE, DELETE` on the
   others.
5. Lists exposed to the UI are **newest first** with a deterministic tie-breaker (`created_at DESC, id DESC`),
   per the repository rule; documented exceptions: chat/event streams and logs (ascending by sequence).
6. **The hub does not delete** ([E-66](../KONZEPT.md#e-66), [ADR-111](../adr/111-bounded-hub-storage.md) §7). Where a
   note below says that the hub deletes, purges, prunes, removes, expires, overwrites, replaces or resets a row or a
   column, the live table changes as described, but the old row is kept (§2.10): in `hub.row_history` by the trigger
   `hub.keep_row()`, or, for the bulk tables, in the archive `hub.<table>_removed` the retention job moves it into.
   Exempt are only the tables and columns §2.10 names, each with its reason. No API reads the kept rows.

## 2. Hub schema `hub`

The community tables (`community_*`, migration 0014) are specified in `14-community.md` §2 (KOR-26, ADR-069).

### 2.1 Principals, authentication

| Table | Columns | Notes |
|---|---|---|
| `principal` | `id` PK, `kind` text CHECK in (`user`,`device`), `created_at`, `disabled_at` NULL | |
| `user_identity` | `user_id` PK→principal, `kem_pub` bytea(32), `sig_pub` bytea(32), `recovery_id` text UNIQUE, `created_at`, `id_sig` bytea(64) NULL, `id_invite_seq` NULL (both or neither) | identity public keys; `id_sig` = the identity proof of a registration through the platform invitation at `id_invite_seq` (ADR-060) |
| `user_settings` | `user_id` PK, `model_access` text CHECK in (`auto`,`subscription`,`api_key`,`platform`) default `auto`, `model_id` text NULL, `locale` text CHECK in (`de`,`en`) default `en`, `fallback_own_to_dfx` bool default false, `fallback_operator_to_platform` bool default true (KOR-50, [ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §1), `updated_at` | plaintext preferences |
| `identity_bundle` | (`user_id`,`slot`) PK, `ct` bytea, `updated_at` | slots `passkey:<b64u id>`, `recovery`; with [ADR-563](../adr/563-one-account-model.md) (AUTH-03) also `password`, `passphrase:<b64u id>` and `key:<key_id>` (`04-crypto.md` §4.1), each written with `method_sig` |
| `hosted_orchestrator` | `user_id` PK, `task_id` UNIQUE FK task (cascade), `created_at` | the user's hosted orchestrator, kept for the hub code of the previous release (ADR-320, ADR-432 §7, ADR-763; migration `0053_hosted_orchestrator`) |
| `hosted_orchestrator_task` | `task_id` PK FK task (cascade), `user_id` (unique, migration `0097_hosted_orchestrator_one_per_user`; index with `created_at`), `created_at`, `number` (≥ 1; 1 since ADR-763) | one row per hosted orchestrator of a user (ADR-432 §7; migration `0088_hosted_orchestrator_tasks`), at most one per user (ADR-763 §2): the hub refuses a second one under the user's lock, and the unique index refuses it in the database (`409 orchestrator_unavailable`, `exists`); the hub reads it together with `hosted_orchestrator` |
| `passkey` | `credential_id` bytea PK, `user_id`, `public_key` bytea(65) (uncompressed P-256 point; only ES256 is offered and accepted), `sign_count` bigint, `transports` text[], `prf_seen` bool, `created_at`, `last_used_at`, `removed_at` NULL | verification via `agent_core.passkey` |
| `ceremony` | `id` PK, `kind` CHECK in (`register`,`login`,`add_passkey`,`recovery`,`recovery_rotate`), `challenge` bytea(32), `user_id` NULL, `invite_id` NULL, `hub_value` bytea NULL, `created_at`, `expires_at` (= +300 s), `used_at` NULL, `pairing_id` NULL (a login that confirms an agent pairing, KOR-24) | leaves the table after 1 day (job `auth.ceremony_purge`); the row is kept in `row_history` without `challenge` and `hub_value` (§2.10); exported for the org's users with `challenge` replaced by 32 zero bytes, `hub_value` replaced by 32 zero bytes where it was set (NULL stays NULL) and `expires_at` = `GREATEST(LEAST(expires_at, export time), created_at + 1 µs)`, `used_at` untouched; both consume paths refuse `expires_at <= now` (`auth/ceremonies.py:160`, `auth/recovery.py:220`), so a restored ceremony never completes (a ceremony without a user goes by its pairing's user or session, else with the org of its invitation, a platform invitation's hub-wide, otherwise into no export); `recovery_rotate`: passkey proof before a recovery code is replaced or a further passkey is added (`03-api.md` §4.1, KOR-01, `04-crypto.md` §5.6) |
| `browser_session` | `key_id` text PK (`session.<32 hex>`), `user_id`, `credential_id`, `public_key` bytea (P-256 point), `statement` text, `created_at`, `expires_at`, `ended_at` NULL, `pairing_id` NULL (KOR-24) | with [ADR-563](../adr/563-one-account-model.md) (AUTH-03) the session names its sign-in method (`method_id`, a new table of the methods) instead of requiring `credential_id`; the recovery session has none (`04-crypto.md` §5.14.6) |
| `agent` | delegated agent access of a user (`11-agent-access.md` §2, migration 0010): `id` PK, `user_id` NULL, `kem_pub`, `sig_pub`, `state`, `bundle_ct`, `label_ct`, `claim_hash`, `claim_misses`, `source`, `created_at`, `expires_at`, `confirmed_at`, `claimed_at`, `last_used_at`, `revoked_at`; hub migration 0026 (ADR-082): `own_identity` bool, `held_identity` bool (default true), `gen` int NULL, `cert` bytea(64) NULL, `user_ct` bytea NULL (sealed user anchor, in `bundle_ct`'s place), `session_id` uuid NULL, `revoked_reason` NULL CHECK in (`revoked`,`replaced`,`unclaimed`,`session_ended`); KOR-57 stage b (migration 0031, ADR-082 §6): `device_id` uuid NULL and `device_sig` bytea(64) NULL (exactly with `session_id`: the orchestrator session's device and its signature over the keys' fingerprint), `handover_sig` bytea(64) NULL (the task owner's signature over `handover_ct` of a session row) | a confirmed or active row holds `bundle_ct` or `user_ct`; an own-identity row has `cert` and `gen` and no `bundle_ct`; `gen` counts per user (`max+1`), so an own-identity row is revoked (`unclaimed`), never deleted |
| `request_nonce` | (`key_id`,`nonce`) PK, `seen_at` | rows older than 600 s leave the table on insert (legacy rule) and by the job `request_nonce.purge`; since E-66 they move to `request_nonce_removed` (§2.10); the replay check reads only this live table; columns `owner_kind` text NULL CHECK in (`device`,`user`,`session`,`hub`,`none`) and `owner_id` uuid NULL (`20261210092541_removed_archives`, backfilled; BEFORE INSERT trigger `request_nonce_owner` with `hub.nonce_owner(text)` fills them when none is given); exported by the owner of its key (`NONCE_ROWS`): a `device.` key with its device's org, an `agent.` or `session.` key with the orgs of its user (from the live tables or their kept delete rows; an `agent.` key without a user with its session's org), `platform-root` hub-wide, a key without any owner or of no known form (`none`) in no export |
| `device` | `id` PK→principal, `kind` CHECK in (`platform`,`org`), `kem_pub`, `sig_pub`, `owner_org` NULL, `state` CHECK in (`pending_certification`,`active`,`decertified`,`removed`), `enrolled_at`, `certified_seq` NULL, `agent_version`, `os`, `arch`, `capacity` jsonb (`{"vm_memory_budget_mib","vm_memory_used_mib","vm_slots_total","vm_slots_free","pool_ready"}` plus the optional counters and settings of ADR-075 §2), `updated_at`, `offline_since` NULL (KOR-58), `features` text[] (capabilities announced on the last live-channel connection, e.g. `log.admit`; ADR-060), `name_hint` text NULL (the hardware name the runner proposed with its newest live-channel connection, header `Agent-Device-Name`, e.g. "Mac Studio M5 Ultra"; migration 0049), `placement_paused_at` timestamptz NULL, `placement_paused_by` uuid NULL, `placement_pause_reason` text NULL (a platform operator closed the device for new sessions: since when, which user with the platform role `operator`, and the operator's reason of 1-200 characters; all three set together or all three NULL; migration `0091_device_placement_pause`, ADR-075 addendum 11), `load_score` smallint NULL CHECK 0-100 and `load_measured_at` timestamptz NULL (the device's current load score and the hub's time of its measurement: a copy of the newest row of `device_load`, written with it in the heartbeat's transaction and never moved back to an older time; both NULL for a device that never reported a measurement, both set otherwise; migration `20261210092700_device_load`, ADR-819 §3) | the scheduler reads the pause on every placement and counts a closed device as offline, and places a new session on the eligible device with the lowest `load_score` that is fresh - measured at most 30 s before the hub's clock (03-api.md §4.6.2). The load measurement of a heartbeat (`cpu_use_pct`, `memory_use_pct`) is never part of the stored `capacity`: `device_load` and the two columns hold it. A stored `capacity` of a heartbeat before ADR-819 may still hold `cpu_load_pct` and `cpu_load_max_pct`: the hub reads neither (`Capacity.of` takes only the counters it knows), they give no score, and the device's next heartbeat replaces the object |
| `device_presence` | `device_id` PK, `hub_instance` text, `connected_at`, `last_heartbeat_at`, `inbox_drained` uuid[] NULL (the scopes the device's last pull with cursors and without `kinds` drained; NULL after a connect until the next pull; migration 0063_device_pull_epochs), `disconnected_at` timestamptz NULL (when the connection of the row ended by disconnect or expiry; NULL while it lasts; the trigger `device_presence_kept` clears it on every write that changes `connected_at`, skips a heartbeat of an ended connection and never lets the row of an ended connection be deleted and writes a deleted row back as ended, also against the previous hub code, whose reads count an ended row as online during a rollout until its heartbeat leaves the online window; migration 0095_device_presence_kept) | online ⇔ `disconnected_at` NULL and heartbeat < 30 s ago; the row is never deleted: `last_heartbeat_at` is the device's last contact time (`last_seen_at` of the device lists, also while offline; for a device offline when migration 0095_device_presence_kept ran, the migration carries over the last contact the hub recorded in its audit as an ended row: the time the hub saw the connection end, which for an expiry lies at most the online window plus the expiry interval after the last heartbeat; only a device without an audited contact has no row); a connect rewrites it for the new connection; `inbox_drained` is still written by the pull and kept (E-66), but the scheduler no longer reads it (ADR-819 §4, 03-api.md §4.6.2) |
| `device_enrollment` | `invite_id` PK, `device_id`, `request` jsonb (enrollment body incl. signatures), `created_at`, `certified_at` NULL | platform devices; org devices since `enroll_org` writes it (certified at once, hub migration 0064 for the org devices enrolled before, E-47) |
| `invite` | `id` text PK (= `invite_id`), `scope` CHECK in (`platform`,`org`), `kind` CHECK in (`user`,`device`), `org_id` NULL, `log_seq` int NULL, `created_by`, `created_at`, `expires_at`, `registered_user` NULL (user registered through this invitation; at most one), `registered_at` NULL, `used_at` NULL, `used_by` NULL, `revoked_at` NULL, `package_ct` bytea NULL, `pk_inv` NULL (public invitation key, ADR-043; required to register) | package deleted (set NULL) on use, revocation or expiry; an org invitation that the membership log revokes with the `remove` or demotion of its creator (`04-crypto.md` §4.7) gets `revoked_at` (the receipt time of that entry; a later `invite_revoke` of it is refused) and loses its package by the log projection, also in a rebuild, unless it was used; the log projection is the only writer of `revoked_at` of an org invitation (also for `invite_revoke`), and hub migration `0089_invite_creator_ended` marks the rows stored open before that rule in the same way; platform user invitations from the operator CLI also appear as `platform_entry` type `user_invite`; registrations without accept/genesis within 24 h are deleted and `registered_user` reset |

### 2.2 Organizations, logs, keys

| Table | Columns | Notes |
|---|---|---|
| `org` | `id` PK, `private` bool, `platform_access` bool [P] (true for private orgs created from a platform invitation; else from the latest `org_platform_access` platform-log entry, ADR-026, and without one from the switch `open_platform_access`, ADR-079), `platform_access_grant` bool NULL [P] (the latest `org_platform_access` of the org; migration 0023), `default_wg` uuid, `created_by`, `created_at`, `log_head_seq` int, `log_head_hash` text, `rotation_pending` jsonb (list of `{scope,scope_id}`) | |
| `membership_entry` [AO] | (`org_id`,`seq`) PK, `entry_text` text (canonical JSON of the entry), `entry_hash` text UNIQUE, `type`, `by_id`, `subject_id` NULL, `received_at` | appended under `SELECT … FOR UPDATE` of `org` row |
| `platform_entry` [AO] | `seq` PK, `entry_text`, `entry_hash` UNIQUE, `type`, `subject_id` NULL, `received_at` | |
| `org_member` [P] | (`org_id`,`principal_id`) PK, `kind` (`user`/`device`; an agent of the log never gets a row, ADR-082), `role` CHECK in (`admin`,`member`,`device`), `joined_seq`, `removed_seq` NULL, `consented` bool default true | `consented` false for a user that entered by `admit` (ADR-060): the org's devices are not eligible for its `CK` |
| `wg` [P] | `id` PK, `org_id`, `is_default` bool, `created_seq`, `archived_seq` NULL | |
| `wg_access` [P] | (`wg_id`,`user_id`) PK, `access` CHECK in (`read`,`write`), `granted_seq`, `revoked_seq` NULL, `inherited` boolean (only with `read`; KOR-34) | the effective access: default wg rows created for every member; `inherited` rows give every admin `read` on every other workgroup (ADR-058); credential eligibility ignores inherited rows |
| `wg_device` [P] | (`wg_id`,`device_id`) PK, `assigned_seq`, `unassigned_seq` NULL | effective assignments: explicit and through the organization (ADR-075) |
| `org_device` [P] **(new, ADR-075)** | (`org_id`,`device_id`) PK, `assigned_seq`, `unassigned_seq` NULL | assignments to the whole organization |
| `wg_placement` **(new, ADR-075)** | `wg_id` PK, `device_id`, `vm_id` NULL, `set_by`, `set_at` | the workgroup's default device and VM for new tasks |
| `wg_vm_policy` **(new, ADR-112)** | `wg_id` PK, `vm_per_task` bool, `set_by`, `set_at` | a test workgroup: every task runs in a fresh VM of its own, deleted after the task (hub migration 0048) |
| `platform_role` [P] | (`user_id`,`role`) PK, `granted_seq`, `revoked_seq` NULL | role `inviter`, `operator` (ADR-079) or `support` (ADR-096) |
| `support_person` [P] | `user_id` PK, `active` (in the support roster of the verified platform log), `name` NULL (1–64, set by the operator), `changed_at` | ADR-096, hub migration 0038; rebuilt from the platform log, the name kept |
| `support_release` [P] | `wg_id` PK, `org_id`, `access` CHECK in (`read`,`write`), `granted_seq`, `granted_at` | the active `support_grant` per workgroup (ADR-096), a projection of the membership log |
| `support_access` | (`wg_id`,`user_id`,`granted_seq`) PK, `first_at` | the first access of a support person under a release (the notification `support.access` once) |
| `platform_policy` [P] | `name` PK (`open_platform_access`, `open_platform_invites`), `on` bool, `seq` | the switches of the platform log (ADR-079, migration 0023); a switch without a row is off |
| `scope_epoch` | (`scope`,`scope_id`,`epoch`) PK, `created_at`, `created_seq` NULL | scope ∈ `org`,`wg`,`cred`; current = max epoch |
| `key_wrap` | (`scope`,`scope_id`,`epoch`,`recipient_id`) PK, `wrap` bytea, `wrapped_by`, `sig` bytea, `created_at` | insert-only by convention; `org`/`wg` wraps are deleted when the recipient is removed from the org, `cred` wraps are kept (the browser rotates `CK` away from holders it does not entitle, `06-web.md` §11 job 5, KOR-04) |

### 2.3 Events

| Table | Columns | Notes |
|---|---|---|
| `scope_head` | `scope_id` PK, `scope` text, `seq` bigint | `UPDATE … SET seq = seq + 1 RETURNING seq` inside the insert transaction ⇒ gapless per scope |
| `event` [AO] | (`scope_id`,`scope_seq`) PK; `id` UNIQUE; `scope`, `org_id`, `wg_id` NULL, `task_id` NULL, `session_id` NULL, `author_id`, `author_kind` (`user`,`device`,`agent`: an own-identity agent, ADR-082), `kind`, `ref` text, `epoch`, `ts` (header), `lh` int, `header_text` text (canonical), `ct` bytea, `sig` bytea(64), `size` int, `origin_device_id` NULL, `origin_seq` bigint NULL, `received_at` | indexes: (`task_id`,`scope_seq`), (`session_id`,`kind`,`scope_seq`), (`session_id`,`scope_seq`) WHERE `session_id` IS NOT NULL (newest-first pages of a session, KOR-35), (`kind`,`ref`), (`received_at`), (`scope_id`,`epoch`,`scope_seq`) (the first event of a held epoch for the device pull, migration 0063_device_pull_epochs); the one exception to [AO]: `session.terminal` rows go through `hub.prune_terminal` (principle 2) |
| `event_pruned` **(new, HOT-37, ADR-111 §2)** | `scope_id` PK, `events` bigint, `seq_xor` bigint, `bytes` bigint, `updated_at` | what the terminal cleanup removed per scope (count, XOR of the `scope_seq`, sealed bytes), written only by `hub.prune_terminal`; writer `SELECT, INSERT, UPDATE` (no DELETE: the counts only grow); exported; the restore accepts exactly the gaps it accounts for (hub migration 0051) |
| `device_stream` | `device_id` PK, `last_origin_seq` bigint | gapless device outbox (§5) |

Retention: events are kept for the lifetime of the organization, except `session.terminal`: none is kept (rule E-46,
the hub refuses the kind), the stored ones are deleted by `agent-hub storage-cleanup --phase terminal` (ADR-111 §2;
under E-66 a recorded exception until the owner decides between E-46 and E-66, §2.10). Size limits from `04-crypto.md` E8.

### 2.4 Tasks, sessions, VMs

| Table | Columns | Notes |
|---|---|---|
| `task` | `id` PK, `org_id`, `wg_id`, `owner_id`, `github_identity` NULL (KOR-47), `state` CHECK in (`scheduling`,`starting`,`working`,`idle`,`failed`,`closed`), `state_reason` NULL, `created_at`, `state_at`, `last_activity_at`, `closed_at` NULL, `placement_device_id` NULL, `placement_vm_id` NULL (the chosen device and VM, ADR-075 §6), `number` bigint (KOR-52: 1, 2, 3 … per organization, set by the trigger `task_number` from `task_counter`; UNIQUE (`org_id`,`number`)) | title only in `task.meta` events, the main agent's name only in `task.agent_name` events |
| `task_transition` [AO] | (`task_id`,`seq`) PK, `state`, `reason`, `at`, `by_id` | |
| `task_link` | `id` PK, `org_id`, `from_task_id` FK `task` ON DELETE CASCADE, `to_task_id` FK `task` ON DELETE CASCADE, `kind` CHECK in (`relates`,`blocks`,`duplicates`), `created_by`, `created_at` (organization and user without a foreign key, like `task`); CHECK `from_task_id` <> `to_task_id`; unique index `task_link_pair` (LEAST(`from_task_id`,`to_task_id`), GREATEST(`from_task_id`,`to_task_id`), `kind`) (one link of a kind per unordered pair: `relates` both ways would be the same link, mutual `blocks`/`duplicates` contradict); indexes `task_link_from` (`from_task_id`) and `task_link_to` (`to_task_id`); at most 1000 links per task (checked by the hub under the row locks of both tasks) (hub migration `0082_task_links`, ADR-455 §4) | a link between two tasks of one organization: IDs, a code and a time only; `blocks` reads "is blocked by" and `duplicates` "is duplicated by" from `to_task_id`; written only by `agent_hub.tasks.links` |
| `task_pin` | `id` PK (UUIDv7), `user_id`, `task_id`, `org_id`, `pinned_at`, `unpinned_at` (null while open; user, task and organization without a foreign key); unique `task_pin_open` (`user_id`,`task_id`) WHERE `unpinned_at` IS NULL, indexes `task_pin_user` (`user_id`,`org_id`,`pinned_at` DESC) WHERE `unpinned_at` IS NULL and `task_pin_task` (`task_id`); writer grants SELECT, INSERT, UPDATE (hub migration `0096_task_pins`, ADR-715) | a pin of a task by a person to the top of "Who started whom": IDs and times only, stored centrally (rule E-50) so the same order holds in every browser and the agent tool; an unpin sets `unpinned_at` and keeps the row, a new pin adds a row (the hub does not delete, E-66); only open pins count; written only by `agent_hub.sessions.starts`; exported with the org |
| `session` | `id` PK, `task_id`, `org_id`, `wg_id`, `owner_id` (task owner), `github_identity` NULL (KOR-47), `device_id` NULL, `vm_id` NULL, `parent_session_id` NULL, `origin_operation_id` NULL, `depth` int (0 = main), `state` (§2.4.1), `state_reason` NULL, `model_access` CHECK in (`subscription`,`api_key`,`platform`) NULL, `model_id` NULL, `agent_kind` default `claude-code`, `agent_version` NULL, `estimate_ms` int NULL, `created_at`, `ready_at` NULL, `first_working_at` NULL, `ended_at` NULL, `context_restore` CHECK in (`restored`,`fallback`) NULL, `context_reason` NULL (closed list `contracts/common.json#/$defs/context_reason`), `interrupted_at` NULL, `interruption_ended_at` NULL, `failover_of` NULL, `redeliver_event_id` NULL, `restore_object` NULL (KOR-58), `orchestrator_at` timestamptz NULL (KOR-57, hub migration 0032: the task owner's latest request to make the session the main orchestrator, `11-agent-access.md` §11), `recovery_of` NULL, `recovery_cause` NULL, `recovery_attempt` smallint NULL, `placed_at` NULL (HOT-51, migration 0059), `local_seen_at` timestamptz NULL, `local_control` CHECK in (`interrupt`,`stop`) NULL (the last call of a local session's starter's agent and a control kept for it; ADR-308 second revision, hub migration 0065; history only since ADR-484 and migration `0076_local_sessions_removed`, nothing writes them), `bound_family` CHECK in (`claude`,`openrouter`) NULL, `bound_model_id` NULL (ADR-791, hub migration `0101_session_model_binding`: the provider family and model the session is bound to, set once by its first transition that reports a model access - `subscription`/`api_key` are `claude`, `platform` is `openrouter` - and never changed afterwards, which the trigger `session_binding_fixed` enforces; `bound_model_id` NULL is the family's default model; read as `session_row.binding` and handed to the device as `binding`, to a successor with `failover_of` as well, and the parent's binding to a child whose parent runs on another device and whose task has no model while the child has none of its own, ADR-631 §7, which the child's device drops for a child whose request named a model) | `context_*`: how a main session continued the conversation (ADR-072 §7, KOR-33): `fallback` always with a fallback reason (`context_missing`, `context_invalid`, `context_unavailable`, `version_incompatible`, `restore_failed`, `model_family_changed` - the checkpoint's session was served across provider families, ADR-791, hub migration `0101_session_model_binding`); `restored` with no reason or `workspace_partial`/`workspace_omitted`/`golden_switch` (the session's VM was switched to a newer golden while it was paused, ADR-093 §4); null with no reason (checked by the constraint `session_context_reason`) |
| `task_attention` [P] | `task_id` PK, `org_id`, `wg_id`, `owner_id`, `category` CHECK in (`needs_decision`,`blocked`,`working`,`done`), `reason` (code), `ref_kind` CHECK in (`operation`,`session`) NULL, `ref_id` NULL, `since`, `seq` ≥ 1, `subagents_total`, `subagents_active` (subagent sessions not `stopped`/`failed`), `updated_at`; CHECK (`ref_kind` NULL) = (`ref_id` NULL); indexes (`org_id`,`category`,`since` DESC,`task_id` DESC), (`wg_id`,`category`,`since`), (`owner_id`,`category`,`wg_id`); `event` gets the partial index (`task_id`,`received_at` DESC) WHERE `kind` = `prompt` | projection, ADR-076 (KOR-39); derived from task, session and operation metadata; written by `agent_hub.attention.store.refresh`, and by `agent_hub.attention.store.announce`, which only raises `updated_at` and resends the record after a change of the task's chosen device (contracts/changes/ATTENTION-STATE.md); exported with the org |
| `session_transition` [AO] | (`session_id`,`seq`) PK, `state`, `reason`, `at` (device clock), `received_at`, `reported_by` | drives the countdown status list |
| `session_release` [AO] | (`session_id`,`seq`) PK, `kind` CHECK in (`requested`,`answered`,`cut`,`closed`), `at` (hub time of the change), `requested_at`, `target` NULL, `cut`, `event_id` NULL (CHECK `cut` = (`event_id` NOT NULL)), `need_mib` ≥ 0, `outcome` CHECK in (`releasing`,`cutting`,`busy`) NULL, `closed_at` NULL; no foreign key, the writer may only add rows (hub migration `0103_task_move_marks`) | ADR-631, KONZEPT E-66: the release mark of a main session (`session.release_*`, below) after each change - a request, the device's answer, its cut with the turn's prompt, the clearing of the mark - kept for good, so the next request, which replaces the columns, loses nothing (`agent_hub.sessions.prompts.release_history`); exported with the org |
| `task_mode` | (`task_id` FK `task`,`mode`) PK, `version`, `state` CHECK in (`on`,`off`), `chosen_by`, `way` CHECK in (`web`,`tool`,`sentence`,`inherited`), `op_id` NULL (always set for `sentence`), `origin_task` NULL (set exactly for `inherited`), `changed_at`, `changed_by` NULL (the hub), `reason` CHECK in (`person`,`session`,`chooser_left`) NULL, `driver_state` jsonb NULL, `settings_sealed` jsonb NULL; index (`chosen_by`) WHERE `state` = `on` (hub migration 0057, KOR-75) | working modes of a task (ADR-098 §3, [18-working-modes.md](18-working-modes.md)); written only by `agent_hub.modes.store` through the ways of ADR-098 §3, never by a migration or by default; exported with the org |
| `vm` | `id` text PK (`vm-<8 hex>`), `device_id`, `wg_id` NULL, `state` CHECK in (`pool`,`assigning`,`running`,`stopping`,`stopped`,`deleted`), `golden_version`, `cpus`, `memory_mib`, `disk_gib`, `created_at`, `state_at`, `upgrade` jsonb NULL, `replaced_by` NULL, `switch_requested_at` NULL, `switch_requested_by` NULL (hub migration 0035, KOR-70) | reported by runner; `upgrade` is the switch status of an outdated workgroup VM (`contracts/common.json#/$defs/vm_upgrade`, NULL once current), `replaced_by` the VM of the newest golden that replaced it; `switch_requested_*` a member with administration rights who asked for the switch now (until the VM is current or deleted, ADR-093) |

Model access with fallback (KOR-50, migration `0025_model_fallback`,
[ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §§4–5) adds `task.model_consent` bool
default false (a person allowed DFX access for the task while its own access is used up), `session.wait_until`
timestamptz NULL and `session.dfx_choice` bool default false (the wait of a session suspended with
`model_quota_exhausted`) and `task_attention.wait_until` timestamptz NULL (the time a `quota_wait` / `quota_choice`
record continues by itself). The model of a task (KONZEPT E-65, hub migration `0094_task_model`,
[ADR-641](../adr/641-choose-the-model-of-every-task.md) §1) adds `task.model_id` text NULL (the form of a model ID):
the model chosen for the task, NULL for the owner's default (`user_settings.model_id`). HOT-52 (hub migration `0074_github_wait`): `session.github_wait_until` and
`session.github_wait_at` timestamptz NULL - the earliest end of the GitHub quota waits of the session's operations and
the device time of that report (item `session_wait` with `cause: github_quota`); a live session's wait gives the task
`working/github_wait` with that time.

Process analysis (KOR-53, [ADR-097](../adr/097-process-analysis.md), migration `0039_process_analysis`):
`task.analysis` jsonb NULL (`{scope: org|wg, since, until}` of an analysis task, plaintext metadata of the request);
indexes `session (wg_id, created_at DESC, id DESC)`, `operation (wg_id, created_at DESC, id DESC)` and `audit (wg_id,
seq DESC) WHERE wg_id IS NOT NULL` for the session reads of one workgroup's usage, operations and audit.

Captured tasks (KOR-77, [ADR-107](../adr/107-captured-tasks.md), migration `0044_captured_tasks`): `task.status` text
NOT NULL (`todo`, `inProgress`, `completed`; default `inProgress`), `task.urgency` text NOT NULL (`low`, `normal`,
`high`, `urgent`; default `normal`), `task.assignee_id` uuid NULL (a user of the organization) and `task.topic_id` uuid
NULL (the `ref` of a sealed `topic.profile` event of the organization) - IDs and codes only. Existing tasks are
`completed` when closed and `inProgress` otherwise. The BEFORE INSERT OR UPDATE trigger `task_status` keeps closed ⇔
completed (a row written `closed` gets `completed`, a row leaving `closed` with `completed` gets `inProgress`) and the
check `task_status_closed` states it. A captured task is a row without any session: state `idle`, status `todo`, one
transition `idle`. Indexes `task (wg_id, status, last_activity_at DESC, id DESC)` and the partial `(wg_id,
assignee_id, …) WHERE assignee_id IS NOT NULL`, `(wg_id, topic_id, …) WHERE topic_id IS NOT NULL` bound the filtered
lists.

Jira-like tickets ([ADR-455](../adr/455-jira-like-tickets.md), migration `0082_task_links`): the links between two tasks
are the table `task_link` above; custom fields, their values, labels and saved views are sealed events
(`topic.fields`, `task.fields`, `label.profile`, `view.profile`, `04-crypto.md` §4.3) and add no column. The history of
a task is read from its audit rows (`task.create` carries the initial `urgency`, `assignee_id`, `topic_id` and
`imported`, §2.9) and its signed events; there is no history table.

Tasks the system books as completed (HOT-53, migration `0058_task_completion`): `task.completed_by` text NULL (`user`,
`system`, `agent`) names who closed a task as completed - a person, the system after the pull requests the task opened
all ended, or its own agent; NULL while it is open and for a task closed before the migration (check
`task_completed_by`: set only while `closed`; every path that leaves `closed` clears it). `pr_link.outcome` text NULL
(`merged`, `closed`), `pr_link.outcome_at` (GitHub's time of it) and `pr_link.outcome_seen_at` (the hub's time of the
device's report) record what became of a pull request a task opened (check `pr_link_outcome`: all three or none).
The hub serves `outcome` and `outcome_at` on every link row and counts a task's links on its row (`pr_links`, and
`pr_open` = those whose `outcome` is NULL; contracts/changes/PR-LINKS.md); nothing of it is stored twice.

The "no PR" mark (contracts/changes/DRAFT-PR.md, migration `0066_pr_missing`): `session.draft_missing_since` timestamptz
NULL is the first change of a repository the session's task made without a pull request its guest knew, as the device
reported it (outbox audit `session.pr_missing {since}`; the first report of a session stays). The task row names
`no_pr_at` = the earliest of its sessions plus ten minutes (`NO_PR_AFTER`) while the task is open and has no `pr_link` whose
`outcome` is not `closed`; the task list shows "No PR" from that time on.

Agreements with people ([ADR-351](../adr/351-agreements-with-people-on-the-platform.md), migration
`0054_person_requests`): `task.request_operation_id` uuid NULL (the `person.request` that captured the task, unique
where set; its session is pinged with the answers), `task_attention.ref_kind` also `user` (`needs_decision/assigned`:
the person a `todo` task captured for another person than its owner waits for), the notification kind `task.reply`.

Device failure (KOR-58, ADR-087, migration `0031_device_failure`): `device.offline_since` (hub time the device went
offline; cleared by a connect or heartbeat); `session.interrupted_at` (an active session of a failed device; it
stays) and `interruption_ended_at` (its device was back before a move; interrupted while the first is newer),
`failover_of` (the lost session a successor continues), `redeliver_event_id` (the prompt a lost session hands to its
successor again), `restore_object` (the checkpoint pinned for a successor).

A task that moves off a device short of room (ADR-631, hub migration `0103_task_move_marks`; a mark is set only while
the hub runs with `AGENT_HUB_CAPACITY_MOVE=1`, off until implementation step 5 is merged; with the gate off an open
mark is still cleared - by the job's `marks.expire` and at the end of the session, whose carry-over completes the move
of a session released before - and kept in `session_release`, so switching the gate off strands no mark): on the main
session the hub asks to release, the mark `release_requested` - `session.release_requested_at` (hub time of the
request; not a state, the session keeps its state) and `release_closed_at` (cleared again on `busy`, without an
answer within `RELEASE_TIMEOUT`, or at the end of the session; the mark is open while the first is set and the second
is not), `release_target` (the device with room the hub chose, `ON DELETE RESTRICT`), `release_cut` (the request
cuts a turn that waits for a work VM,
ADR-631 §6) with `release_event_id` (the queue prompt of that turn, set exactly with a cut; CHECK
`session_release_mark`), `release_outcome` (`releasing`, `cutting` or `busy`, the device's outbox item
`session_release`) and `release_need_mib` (integer ≥ 0: the task's need at the request - its work VMs and its starts
waiting in a VM start queue -, booked on the target while the mark is open and for the next session until it has a VM,
also after the device withdrew the waiting start at a cut; CHECK `session_release_mark`: set exactly when
`release_requested_at` is set, kept after the mark is cleared like `release_target`); on the next main session a move
created, `moved_from` (the released session, unique: at most one next session per release) and, after a cut,
`failover_of` = the cut session, read as `session_row.cut`; on the task, `task.moved_at` (its newest move to another
device: the cooldown `MOVE_COOLDOWN` of the job `capacity.rebalance`; a request answered `busy` or not answered starts
none) and `task.move_after_turn` (set while a turn that could not be cut runs, ADR-631 §6 step 5). The reason with
which the device ends a released session `stopping` and `stopped` is the session failure reason `device_short`
(`contracts/enums/session-failure-reasons.json`), the reason of the request and of the audit row `task.moved` is
`contracts/common.json#/$defs/move_reason`. The `release_*` columns hold only the newest request of the session, which
the next request replaces; every request, answer, cut and clearing is kept for good in `session_release` [AO] (KONZEPT
E-66, the hub does not delete; table above), and `moved_from` restricts the delete of the session it names (`ON DELETE
RESTRICT`). A test run handed to a device with room (ADR-631 §8) is booked on the
operation row (`operation.handed_to`, `handed_object`, `handed_mib`) and a handed CI check in `hub.ci_handover`
(migration `0105_handed_runs`, implementation step 5); a child placed on another device keeps its instructions in
`child_prompt` and each run of its jobs in `child_jobs` (migration `0104_child_prompts`, §2.5, implementation step 4);
the hub accepts the outbox item `child_prompt` from migration `0086_child_prompt_item` (the contracts).
`session.outside_claimed_at` (timestamptz NULL) and `session.outside_claim_position` (bigint NULL, ≥ 0; migration
`0108_outside_claims`, ADR-775 section 3, LOKI-02): the hub's time of the newest claim of a start or resume of the
session outside the permitted model access (`POST /v1/device/loki/claim`) and, while that claim is open, the
position of the device's outbox at it; the admission of a log query counts the session as outside while the
position is set, and the hub clears it when it applies a transition of the session that changes its state, other than
`resuming`, from a higher position.

Platform recovery (HOT-51, ADR-371, migration `0059_session_recovery`): `session.recovery_of` (the failed main session
the hub's automatic next attempt continues), `recovery_cause` (its failure reason, a session failure reason),
`recovery_attempt` smallint (the number of the attempt in the row of automatic attempts since the last session a
person caused) and `placed_at` (hub time the scheduler placed the session on a device; the watchdog of the
transitional states measures a placed `requested` session from it).

#### 2.4.1 Session states

`requested` → `vm_assigning` → `vm_ready` → `sandbox_ready` → `agent_starting` → `prompt_delivering` →
`working` ⇄ `idle` → (`suspended` ⇄ `resuming` → `working`) → `stopping` → `stopped`; any state → `failed`.
`ready_at` = first `prompt_delivering`; `first_working_at` = first `working` (= prompt accepted by the
UserPromptSubmit hook). Task state is derived: any session `working` ⇒ task `working`; main session `idle`
⇒ `idle`; main session before `working` ⇒ `starting` (`scheduling` while no device chosen); `failed` if the
main session failed and no retry is pending; `closed` only by user action.

#### 2.4.2 Context checkpoints and pull-request links (KOR-33, ADR-072)

| Table | Columns | Notes |
|---|---|---|
| `context_object` | `id` uuid PK (UUIDv7 of the author device), `org_id`, `wg_id`, `task_id` → `task` **on delete cascade**, `session_id` (a main session), `author_id` (device), `state` CHECK in (`uploading`,`complete`), `chunks`, `size` (sealed bytes stored so far), `epoch` NULL, `digest` NULL, `manifest_text` NULL, `sig` bytea NULL, `created_at`, `updated_at` (last chunk), `completed_at` NULL, `kind` CHECK in (`context`,`log`,`workspace`) default `context` (KOR-43: a log of a test run or work VM job, ADR-080 §3; listing, pruning by `AGENT_HUB_CONTEXT_KEEP`, the device state's `context` and the device downloads see only `context`; logs are pruned beyond `AGENT_HUB_LOG_KEEP` per task and have their own org quota; `workspace` (ADR-631 §8, migration `0105_handed_runs`): the sealed copy of the workspace a `test.run` or the head archive and check a CI check is handed over with, never a checkpoint or a log, uploaded by the session's device for any session of its own and committed with a context manifest, counted in the log quota in a sum of its own while not released, downloaded only by the device the open run or check that names it is handed to, never deleted (KONZEPT E-66): `released_at` NULL (migration `0105_handed_runs`) is set when that run or check ends, expires or fails over, or by `handover.expire` once no open run or check names it for `ORPHAN` (1 h) or its upload got no chunk for 6 h; a released copy is no longer readable, takes no chunk and is refused at a registration, and neither `contexts.expire` nor `storage.context_retention` removes it; that device also stores the log of the run or check for the session) | `complete` ⇔ `completed_at` set, and then epoch, digest, manifest and signature are set. Only complete objects are listed or downloaded. Newest first = (`session.created_at` of its session, `id`) descending (`03-api.md` §4.6.3); beyond `AGENT_HUB_CONTEXT_KEEP` per task (default 1, `agent_hub.config.DEFAULT_CONTEXT_KEEP`; 3 before HOT-37 part 2; each at most `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB since 2026-12-08, a log `AGENT_HUB_LOG_MAX_OBJECT_BYTES`) they are deleted (moved to the archives, §2.10) at the next commit (never one pinned for a successor that has none of its own, HOT-37, ADR-111 §1); a checkpoint holds the transcript, a git reference (`git.json`) and only what git does not hold (the runner leaves out the files of the pushed commit it knows); the checkpoints and logs of a task closed `AGENT_HUB_CONTEXT_CLOSED_DAYS` (default 30) days ago leave the table by the job `storage.context_retention`; no bundle of `github.bundle` enters a checkpoint (ADR-111 addendum 2026-12-08, point C); uploads without a chunk for 6 h leave it by the job `contexts.expire`; since E-66 every such delete is a move into `context_object_removed` / `context_chunk_removed` (§2.10). Quota sums count every object of the org in the live table (except a released `workspace` object) |
| `context_chunk` | (`object_id` → `context_object` on delete cascade, `chunk_index`) PK, `ct` bytea (sealed chunk, `04-crypto.md` §4.11), `sha256` bytea | ciphertext only; inside the transactional backup |
| `context_start_failure` (migration `0073_context_start_failures`) | `session_id` uuid PK, `task_id` uuid, `object_id` uuid (index on both), `failed_at` timestamptz | a main session whose start failed (`sandbox_failed`, `agent_start_failed`) before the agent it restored from checkpoint `object_id` ran, as its runner reported it (`restored_object`); the device state then does not offer that checkpoint to the task's next main session, and never after two rows (`agent_hub.contexts.start_failures`); no foreign key, rows go with their task; in the org export by task |
| `browser_watch` (UNLOGGED, KOR-44) | (`session_id`, `instance` text) PK, `until` timestamptz, `kbps` integer | the watch lease of one hub process for a session's platform browser (13-work-vm.md §13.6): written when the process's first stream watches, renewed every 10 s (`until` = now + 30 s), deleted when its last watching stream ends; not backed up |
| `browser_live` (UNLOGGED, KOR-44) | `session_id` uuid PK, `browser_id` text, `seq` bigint, `frame` jsonb (sealed frame, `04-crypto.md` §4.13), `received_at` | the latest live frame of a watched session only (overwritten per frame, deleted with the last valid lease); ciphertext only; frequent updates of rows up to 512 KiB rely on autovacuum (unlogged, never in a backup) |
| `pr_link` | (`wg_id`,`epoch`,`tag`) PK, `task_id` → `task` on delete cascade, `session_id` NULL, `created_at`, `sealed` text NULL (KOR-48), `linked_by` uuid NULL (KOR-48); CHECK exactly one of `session_id`, `linked_by`; index `pr_link_list` (`wg_id`, `created_at` DESC, `epoch` DESC, `tag` byte order DESC); index `pr_link_session` (`session_id`) (hub migration `0079_pr_link_session`: whether a session registered a link, asked on every log chunk and work VM metric sample, 16 §18.6) | opaque HMAC tag of a pull request (repository and number never reach the hub); the first task keeps a tag, except that the device's link replaces a person's (ADR-084 §1). `sealed`: the AEAD body naming the pull request (`04-crypto.md` §4.11a; 379 b64u characters, NULL for a link an older runner registered); `session_id`: the session whose device registered it after `github.create_pull_request`; `linked_by`: the user who linked it by its address (migration `0028_pr_index`). With `pr_link_watch` and `pr_link_notice` (ADR-608, which hold only its tag, an HMAC conflict key and a sealed notice) and `pr_involvement` (ADR-650) the only tables matching the "no pull-request table" guard of ADR-014 |
| `pr_link_watch` | (`wg_id`,`epoch`,`tag`) PK → `pr_link` on delete cascade, `state` text (`clean`, `conflict`, `checking`, `merged`, `closed`), `conflict_key` text NULL (43 b64u), `checked_at` (the newest report that read the pull request; for a link whose first report was `checking`, that report), `polled_at` (the newest report at all; orders the assignment), `conflict_since` NULL, `told_key` text NULL, `told_at` NULL, `told_session_id` uuid NULL; CHECK `conflict_key` and `conflict_since` exactly with `conflict`, the three `told_*` all or none | the merge state of a link as the device of its task's newest main session last read it (ADR-608, migration `0093_pr_watch`, `POST /v1/device/pr-watch`): `conflict_key` is an opaque HMAC of the workgroup over base tip, head and tag (`04-crypto.md` §4.11b), never a SHA; `told_*` is the conflict a session of the task was told of. Shown as `watch` of `GET /v1/workgroups/{wg}/pr-links`, of the single link read and of the `link` of `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` (ADR-650) |
| `pr_link_notice` | (`wg_id`,`epoch`,`tag`) PK → `pr_link` on delete cascade, `task_id` → `task` on delete cascade, `conflict_key` text, `sealed` text (b64u, at most 24000), `created_at`; index `pr_link_notice_task` (`task_id`) | the conflict notice that waits for a session of the task (ADR-608): sealed by the device under the workgroup key (`04-crypto.md` §4.11b, with the person its turn acts for), handed to the device of the task's next live main session and gone once a session took it, the conflict ended or a newer one replaced it |
| `pr_involvement` | `id` uuid PK, `wg_id`, `epoch`, `tag` (43 b64u), `task_id` → `task` on delete cascade, `session_id` uuid NULL, `user_id` uuid NULL, `role` text (`created`, `adopted`, `pushed`, `rebased`, `resolved_conflicts`, `commented`, `reviewed`, `updated`, `merged`, `read`, `asked`), `sealed` text (379 b64u), `at`, `created_at`; CHECK exactly one of `session_id`, `user_id`, and `user_id` exactly for `asked`; indexes (`wg_id`, `epoch`, `tag`, `at`, `id`) and (`task_id`) | who took part in a pull request (ADR-650, migration `0081_pr_involvement`): one row per succeeded operation that touched it - `id` the operation, `session_id` the acting session (a subagent's too), `at` the hub's end of the operation - or per person who asked a task to work on it (`asked`, `id` of the client). The tag and the sealed body are those of a link (`04-crypto.md` §4.11, §4.11a, bound to the row's task and origin); no foreign key to `pr_link`, so a pull request without a link is involved too. Read with its link and the tasks' sessions by `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` |

#### 2.4.3 Shared sessions (KOR-46, ADR-083)

| Table / column | Content | Notes |
|---|---|---|
| `session.triggered_by` NULL | the person whose instruction created the session: the author of the prompt a main session was created for, the triggering person of the `subagent.request` of a child | ID only; null for rows before KOR-46 or when unknown |
| `operation.handed_to` NULL, `operation.handed_object` NULL, `operation.handed_mib` NULL | a `test.run` the hub handed to a device with room (migration `0105_handed_runs`, ADR-631 §8): that device, the `workspace` object of the copy and the RAM of the run's VM; the run is booked on the device while `accepted` and, once `executing`, until a heartbeat or connect of the device came 15 s after `started_at` (ADR-631 addendum 6), the device reports its steps, events and log for the session, and the copy is released (kept, `context_object.released_at`) at its end; `handed_to` → `device` on delete restrict (KONZEPT E-66) | set at the registration under the audit lock (`agent_hub.handover`) |
| `ci_handover` | `id` uuid PK, `org_id`, `wg_id`, `task_id`, `session_id` → `session` on delete restrict (the owner's session), `source_id` / `target_id` → `device` on delete restrict, `object_id` (the `workspace` object), `memory_mib`, `state` CHECK in (`booked`,`running`,`ended`,`gone`), `cancel` NULL CHECK in (`superseded`,`closed`,`stopped`), `outcome` jsonb NULL (the metadata of the CI result: state, exit code, times, counts, log object, work VM; no output), `started_at` NULL (set when the target reports `running`; a started check is never taken back by its source, D-14), `created_at`, `updated_at` (migration `0105_handed_runs`, ADR-631 §8) | a CI check a device short of room handed to a device with room; booked on the target while `booked` and, once `running`, until a heartbeat or connect of the target came 15 s after `started_at`; `handover.expire` ends one `booked` after 1 h or `running` without a report after 26 h as `gone`; a row is kept with its outcome after the check ended (KONZEPT E-66: the writer has no `DELETE`), and `ci_handovers_out` of the source lists it only while open or for an hour after it ended |
| `operation.triggered_by` NULL | the person whose instruction the operation follows from (the runner's stamp of ADR-070; for a typed turn the attached writer, a guess - none for a typed `subagent.request` or `subagent.instruct`, whose person a child would take over, ADR-636 point 5, ADR-631 §7), for the audit only: it decides no right (KONZEPT E-72, ADR-636), and one that names no active member of the organization leaves the audit without a person | `actor_id` stays the task owner, whose access the operation uses |
| `charge.triggered_by` NULL, `charge_person_daily` | the person of a consumption item (`usage`/`runtime`) and the daily sum per organization, person (null = unattributed) and kind | IDs and amounts only ([A4](../KONZEPT.md#a-4)); booking to the organization unchanged |
| `prompt_withdrawal` | `event_id` PK (a `prompt` event), `task_id`, `requested_by`, `requested_at`, `withdrawn_at` NULL | `withdrawn_at` set at once for a session without device, else when the device reports `session.prompt_withdrawn`; withdrawn prompts leave the routing |

#### 2.4.4 Main agents (KOR-52, ADR-095)

Migration `0037_main_agents`: `task_counter` (`org_id` PK, `last` bigint) and `task.number` (assigned by the BEFORE
INSERT trigger `task_number`, existing tasks numbered per organization by `created_at`, `id`); `session.agent_path`
text NULL (CHECK the form of `contracts/api/objects.json#/$defs/agent_path`, NULL exactly for depth 0; set by the
BEFORE INSERT trigger `session_agent_path`: depth 1 = the next ordinal among the task's depth-1 sessions, deeper =
the parent's path, a dot and the next ordinal among the parent's children; UNIQUE (`task_id`,`agent_path`); existing
children numbered by `created_at`, `id`); the partial index `task_open_owner` (`org_id`,`owner_id`,
`last_activity_at` DESC,`id` DESC) WHERE `state` <> `closed`; `audit.on_behalf_of` uuid NULL and the actor kinds
`main_agent`, `subagent`.

#### 2.4.5 Attachments of prompts (ATT-01, ADR-109)

| Table | Columns | Notes |
|---|---|---|
| `attachment_object` | `id` uuid PK (UUIDv7 chosen by the uploading browser), `org_id`, `wg_id` (no foreign key: `wg` is a projection of the log), `author_id` (the uploading user), `state` CHECK in (`uploading`,`complete`), `chunks`, `size` (sealed bytes stored so far), `digest` NULL, `created_at`, `updated_at` (last chunk), `completed_at` NULL; indexes on `org_id` and on `updated_at` of uploads | `complete` ⇔ `completed_at` and `digest` set. Only complete objects are read. Migration `0045_attachments`; uploads without a chunk for 6 h are moved into `attachment_object_removed` / `attachment_chunk_removed` by the job `attachments.expire` (E-66, §2.10); the quota `AGENT_HUB_ATTACHMENT_ORG_BYTES` sums every object of the org. File name, media type and the prompt that names the object are never stored here (they are inside the prompt's ciphertext) |
| `attachment_chunk` | (`object_id` → `attachment_object` on delete cascade, `chunk_index`) PK, `ct` bytea (sealed chunk, `04-crypto.md` §4.14), `sha256` bytea | ciphertext only; inside the transactional backup |

#### 2.4.6 Work management **(planned, [ADR-906](../adr/906-work-management.md), rule [E-74](../KONZEPT.md#e-74); built by WM-02 … WM-23)**

Specified, not built: until the package named in the last column is merged, the tables and columns of this section do
not exist and §2.4 above is the built state. Exact types, NULL, defaults, foreign keys, indexes and the kind of every
change are listed per package in
[work-management-work-packages.md §4](../work-management-work-packages.md#4-database-changes). Every column holds an
ID, a code of a closed list, a number or a time (principle 1; the classification of ADR-046 is added by each package);
every name and text is sealed in the event kinds of 04-crypto.md §4.3. No row is deleted (principle 6): an object is
archived, ended or voided by a time column. Every table below names its place of §2.10 in the column "Storage" –
`HISTORY` (the trigger `<table>_history` with `hub.keep_row()`, because a route overwrites values), the class `kept`
(the hub only sets columns that were NULL, once; a further change is a new row), `cursor`, `projection`, or
append-only [AO] – and each package adds its tables to `agent_hub.storage.history` and `agent_hub.backup.tables`
accordingly, so the catalog test of §2.10 and the test WM-HUB-nodelete (07-testing.md §2.6) hold.

The hub maintains `rank`, `status_at` and the two projections for every task whatever the state of the feature
switch (ADR-906 §11): the switch gates routes, fields, kinds and jobs, not what the hub keeps, so switching on needs
no data step. A migration assigns no key: a topic has keys from the moment an admin starts them, which the switch
gates; a topic whose keys were started gives every task that gets the topic its next number whatever the switch says.

New columns of `task`:

| Column | Meaning | Package |
|---|---|---|
| `status_id` NULL → `workflow_status`, `resolution_id` NULL → `workflow_resolution`, `status_at` | the status of the task's workflow (NULL: the default status of the category `status`), its resolution while `completed`, the time of the last status change; `status` stays the category code and the invariant closed ⇔ `completed` (migration `0044_captured_tasks`) is unchanged; the trigger `task_status_sync` sets `status_id` to NULL when `status` changes without a `status_id` of the same category, refuses a `status_id` of another category and sets `status_at` on every change of `status` or `status_id` (also when the category changes while `status_id` stays NULL); `status_at` holds only the last change, the earlier ones are the times of the audit rows | WM-02 |
| `issue_type` (`epic`, `story`, `task` default, `bug`, `subtask`, `custom`), `type_id` NULL → `issue_type`, `parent_id` NULL → `task`, `color` NULL | the type, the parent one level above (epic → standard → subtask; checked by `agent_hub.work.types`, at most 500 children) and the colour of an epic | WM-03 |
| `rank` (text, collation `C`, `^[0-9a-z]{1,40}$`, unique per organization) | the one order of the tasks of an organization, computed by `agent_hub.work.rank`; existing tasks are ranked by `created_at`, `id`, every new one by the trigger `task_rank_assign` after the organization's last, under the row lock of its `task_counter` row, so two tasks created at once never share a rank; unique per organization by the deferrable constraint `task_rank_unique` (a spread passes through equal ranks inside its transaction); index (`wg_id`, `rank`) for the list of a workgroup by rank; a person's move is the audit row `task.rank` with the rank before and after; a spread of up to 200 ranks changes no order and writes no audit row, the watched column keeps the ranks before | WM-05 |
| `sprint_id` NULL → `sprint`, `points` `numeric(5,1)` NULL | the one sprint of the task and its story points (0–9999.5 in steps of 0.5) | WM-07 |
| `start_date`, `due_date` (dates, NULL; start ≤ due) | the two standard dates | WM-09 |
| `estimate_seconds`, `remaining_seconds` (integers, NULL) | the original and the remaining time estimate; the time spent is the sum of the live `work_log` rows | WM-16b |

`task` is in `HISTORY` already (§2.10, update only, watched `moved_at`, `move_after_turn`). **Each package adds a
history trigger of its own on `task`, `task_history_<area>` (`hub.keep_row()`, AFTER UPDATE), that watches its new
columns** (a table may have several history triggers, as `credential` and `device`; the existing `task_history` is
not redefined) – `status_id`, `resolution_id`, `issue_type`, `type_id`,
`parent_id`, `color`, `rank`, `sprint_id`, `points`, `start_date`, `due_date`, `estimate_seconds`, `remaining_seconds`
– so every overwrite of one of them, by whatever path (a route, the hub itself, a rule, a job, a spread of ranks, a
work log that lowers the remaining estimate, a trigger, the code of a previous release), leaves the old value in
`row_history`. `status_at` is not watched (the time of the last change of `status` or `status_id`; every earlier one is
the time of the audit row of that change). Who changed what is the audit chain: one row per changed task, also where
one act changes several (`task.fields` with its `reason`, `task.rank`, `task.key`, `task.worklog`,
`task.worklog_void`; the table "Who changed what" of ADR-906, Context). A spread of ranks writes no audit row; the watched column keeps the ranks it overwrote.

A sub-task (`issue_type` of level subtask) always has the `topic_id` of its parent: the hub sets it with the parent,
refuses a different one and changes it only with the parent's topic or with its parent: a sub-task that gets a parent
of another topic gets that topic, which is a move by the paragraph below. An epic may hold children of other topics.

A task that gets another topic (`PUT /v1/tasks/{task}/fields` `{topic_id}`) keeps `status` and `rank`; `status_id`
becomes the one the request names in the same category of the target workflow, else NULL; `resolution_id` the target
workflow's default for a `completed` task, else NULL; `sprint_id` NULL unless the request names a sprint of the target
topic; its key row gets `ended_at` and a new row is added when the target topic has keys; its sub-tasks move with it, all
or none (the move is refused when the caller may not write one of them; ADR-906 §1 item 14). A topic is never removed (ADR-107 §3), so its rows stay.

New tables:

| Table | Columns | Notes | Storage (§2.10) | Package |
|---|---|---|---|---|
| `workflow` | `id` PK, `org_id`, `version`, `created_by`, `created_at`, `archived_at` NULL, `archived_by` NULL | a workflow of an organization; its name is sealed in `workflow.profile`; at most 50 live per organization | `HISTORY` (`version`, the archive mark and its taking back are overwritten) | WM-02 |
| `workflow_status` | `id` PK, `workflow_id` → `workflow`, `org_id`, `category` CHECK in (`todo`,`inProgress`,`completed`), `position`, `initial`, `category_default`, `archived_at` NULL | exactly one live `initial` status per workflow and one live `category_default` per category (partial unique indexes); at most 30 live | `HISTORY` | WM-02 |
| `workflow_transition` | `id` PK, `workflow_id`, `org_id`, `from_status_id` NULL (from every status), `to_status_id`, `conditions` jsonb (codes and IDs of the closed catalog, ADR-906 §1 item 7), `position`, `archived_at` NULL | one live transition per pair; at most 200 live | `HISTORY` | WM-02 |
| `workflow_resolution` | `id` PK, `workflow_id`, `org_id`, `position`, `is_default`, `archived_at` NULL | at most 20 live; exactly one live default per workflow (partial unique index on `workflow_id` WHERE `is_default` AND `archived_at` IS NULL) | `HISTORY` | WM-02 |
| `topic_workflow` | `topic_id` PK, `org_id`, `workflow_id` NULL → `workflow`, `change_pending`, `updated_by`, `updated_at` | the workflow of a topic; no row or NULL: the built-in default workflow | `HISTORY` | WM-02 |
| `workflow_change` | `id` PK, `org_id`, `topic_id`, `from_workflow_id` NULL, `to_workflow_id` NULL, `mapping` jsonb, `requested_by`, `requested_at`, `done_at` NULL | every change of a topic's workflow with its status mapping; the job `work.workflow_change` works it off; how many tasks it moved is the number of its audit rows | `kept` (`done_at` set once) | WM-02 |
| `issue_type` | `id` PK, `org_id`, `level` CHECK in (`epic`,`standard`,`subtask`), `icon` (a code of the closed icon list), `color`, `created_by`, `created_at`, `archived_at` NULL | an own type of an organization; its name is sealed in `type.profile`; at most 50 live | `HISTORY` | WM-03 |
| `topic_type` | `id` PK, `topic_id`, `org_id`, `issue_type`, `type_id` NULL → `issue_type`, `position`, `hidden_at` NULL | the types a topic offers; no rows: the five built-in types | `HISTORY` | WM-03 |
| `topic_key_counter` | `topic_id` PK, `org_id`, `last` bigint | exists from the start of a topic's keys (`POST …/keys/start`); the last key number of the topic | `cursor` (like `task_counter`) | WM-03 |
| `task_key` | (`topic_id`,`number`) PK, `task_id` → `task`, `org_id`, `assigned_at`, `ended_at` NULL; unique (`task_id`) WHERE `ended_at` IS NULL | every key number ever given; a number is never reused, an ended key keeps resolving to its task; filled by the start of a topic's keys and from then on for every task that gets the topic; no migration assigns a key; the prefix is sealed in `topic.work` | `kept` (`ended_at` set once) | WM-03 |
| `board` | `id` PK, `org_id`, `topic_id`, `mode` CHECK in (`scrum`,`kanban`), `swimlane` CHECK in (`none`,`assignee`,`epic`,`urgency`), `estimate` CHECK in (`points`,`time`,`count`), `completed_days`, `backlog_split`, `position`, `version`, `created_by`, `created_at`, `archived_at` NULL | a board of a topic; names sealed in `board.profile`; a topic without a live row has the computed default board; at most 20 live per topic; a board with an active sprint is not archived (`409 conflict`), its future sprints are archived with it, and no task is stranded: the tasks of a topic are on every board of it | `HISTORY` | WM-05 |
| `board_column` | `id` PK, `board_id` → `board`, `position`, `wip_max` NULL, `archived_at` NULL | at most 20 live per board | `HISTORY` | WM-05 |
| `board_column_status` | `id` PK, `board_id`, `column_id` → `board_column`, `status_id` NULL → `workflow_status`, `category` NULL, `ended_at` NULL | which status (or category of the default workflow) stands in which column; one open row per status and board; a changed map ends the row and adds one. When a status goes (archived with `move_to`, or the topic gets another workflow) the hub ends its row and puts the mapped status into the same column unless that status already has one; a live status of the topic's workflow without a row is answered in the board's `unmapped_status_ids` and shown, never silently left out (ADR-906 §1 item 15) | `kept` (`ended_at` set once) | WM-05 |
| `sprint` | `id` PK, `org_id`, `board_id` → `board`, `number`, `state` CHECK in (`future`,`active`,`closed`), `start_date` NULL, `end_date` NULL, `started_at`, `started_by`, `completed_at`, `completed_by`, `position`, `created_by`, `created_at`, `archived_at` NULL | name and goal sealed in `sprint.profile`; at most one active sprint per board (partial unique index); `board_id` is set on creation and never changed, `number` is the next of the board; only a future sprint is archived: its tasks the caller may write get `sprint_id` NULL (audit `task.fields` `reason: sprint_archived`), the others keep the archived sprint's ID; the backlog is the open tasks in no sprint or in a closed or archived one | `HISTORY` | WM-07 |
| `work_status_change` [P] | (`audit_seq`,`task_id`) PK, `org_id`, `wg_id`, `topic_id` NULL, `at`, `kind` CHECK in (`created`,`moved`,`topic`), `from_status_id`, `from_category`, `to_status_id`, `to_category` | projection of the audit rows `task.create`, `task.fields`, `task.close` for the cumulative flow and created against resolved; rebuilt by `agent-hub rebuild-projections`, also for rows from before the package; written whatever the feature switch says | `projection` (from `audit`) | WM-12 |
| `work_sprint_change` [P] | (`audit_seq`,`task_id`,`kind`) PK, `sprint_id` → `sprint`, `org_id`, `wg_id`, `at`, `kind` CHECK in (`added`,`removed`,`completed`,`reopened`,`estimate`), `points_delta`, `seconds_delta` | projection of the audit rows for burndown, burnup, velocity and sprint health: `task.create`, `task.fields` (its `sprint_id`, `points`, `status`, `estimate_seconds` and `remaining_seconds` and its `reason`s), `task.close`, `task.worklog` and `task.worklog_void` (a logged or voided work changes the remaining estimate), `sprint.start` and `sprint.complete`. `points_delta` follows `points`; `seconds_delta` follows the remaining estimate – `remaining_seconds`, while that is NULL `estimate_seconds`, and 0 once the task is completed; rebuilt by `agent-hub rebuild-projections` | `projection` (from `audit`) | WM-12 |
| `automation_rule` | `id` PK, `org_id`, `topic_id` NULL, `trigger`, `trigger_params` jsonb, `conditions` jsonb, `actions` jsonb, `enabled`, `version`, `created_by`, `created_at`, `updated_by`, `updated_at`, `archived_at` NULL | a rule in codes and IDs (catalogs of ADR-906 §8); name and description sealed in `automation.profile`; `updated_by` is the author whose rights the rule acts with; a rule that names a status that goes is disabled by the hub (`enabled` false, audit `automation.disable` `reason: status_gone`) and its author notified | `HISTORY` | WM-14 |
| `automation_event` | `id` PK, `org_id`, `topic_id` NULL, `task_id` NULL, `sprint_id` NULL, `trigger`, `payload` jsonb, `depth`, `cause_run_id` NULL, `created_at`, `processed_at` NULL | a change that may trigger rules, written in the transaction of the change and worked off by the job `work.automation`; a processed row stays | `kept` (`processed_at` set once) | WM-14 |
| `automation_run` [AO] | `id` PK, `rule_id` → `automation_rule`, `rule_version`, `org_id`, `task_id` NULL, `event_id` → `automation_event`, `trigger`, `at`, `result` CHECK in (`done`,`no_match`,`not_permitted`,`failed`,`loop_stopped`,`throttled`), `error_code` NULL, `actions` jsonb, `depth`, `cause_run_id` NULL | the record of every run of a rule | append-only | WM-14 |
| `task_offer` | `id` PK, `org_id`, `task_id` → `task`, `rule_id`, `run_id`, `offered_at`, `answered_at` NULL, `answer` CHECK in (`started`,`dismissed`) NULL, `answered_by` NULL | a rule's offer to start an agent and the person's answer; one open offer per task | `kept` (the three answer columns set once together) | WM-14 |
| `task_watcher` | `id` PK, `org_id`, `task_id` → `task`, `user_id`, `since`, `source` CHECK in (`manual`,`creator`,`assignee`,`mention`,`rule`), `ended_at` NULL, `ended_by` NULL | who watches a task; unwatching sets `ended_at` and keeps the row, watching again adds a row (as `task_pin`); at most 200 open per task | `kept` (`ended_at`, `ended_by` set once together) | WM-16a |
| `task_mention` [AO] | `id` PK, `org_id`, `task_id`, `event_id`, `user_id`, `by_id`, `at`; unique (`event_id`,`user_id`) | who was mentioned in which event of a task, as the writer's client named it | append-only | WM-16a |
| `work_log` | `id` PK, `org_id`, `wg_id`, `task_id` → `task`, `user_id`, `started_at`, `seconds` CHECK 60–604800, `created_at`, `created_by`, `voided_at` NULL, `voided_by` NULL, `replaces_id` NULL → `work_log` | logged work; never changed: an edit voids the row and adds one; the note is sealed in `task.worklog` | `kept` (`voided_at`, `voided_by` set once together) | WM-16b |

Changes of existing tables: `user_settings` (in `HISTORY`, so its trigger keeps the new columns too) gains `theme`
(`system` default, `light`, `dark`; WM-04), `work_notifications` jsonb (WM-16a) and `shortcuts` bool default true
(WM-23); the `kind` check of `notification` (§2.6, in `HISTORY`) gains `task.assigned`, `task.status`, `task.changed`,
`task.mentioned`, `task.due`, `task.agent_offer`, `automation.notice` and `sprint.state` (WM-16a); the `actor_kind`
check of `audit` (§2.9) gains `automation` (WM-14: a rule as actor, `actor_id` = the rule, `on_behalf_of` = its
author). All new tables are exported with their organization.

### 2.5 Operations

| Table | Columns | Notes |
|---|---|---|
| `operation` | `id` PK, `org_id`, `wg_id`, `task_id`, `session_id`, `device_id`, `actor_id` (task owner), `github_identity` NULL, `triggered_by` NULL (KOR-47), `type`, `state` CHECK in (`received`,`rejected`,`accepted`,`duplicate`,`denied`,`executing`,`succeeded`,`failed`,`expired`), `error_code` NULL, `retryable` bool, `dedupe_epoch` NULL, `dedupe_tag` NULL, `duplicate_of` NULL, `attempt` int, `params_event_id` NULL, `result_event_id` NULL, `created_at` (session request time), `decided_at`, `started_at`, `finished_at`, `executor_id` NULL (hub migration `20261210111730_central_executor`; partial indexes `operation_executor_open` (`executor_id`,`decided_at`) WHERE open and `operation_routed` (`device_id`,`decided_at`) WHERE `executor_id` IS NOT NULL) | `executor_id`: the central executor the hub routed an accepted credential operation to (ADR-538 step P1, 03-api.md §8.3); NULL: the session's device executes it |
| `operation_transition` [AO] | (`operation_id`,`seq`) PK, `state`, `error_code`, `at`, `by_id` | |
| `child_prompt` (migration `0104_child_prompts`) | `operation_id` uuid PK → `operation` on delete cascade, `session_id` → `session` on delete cascade (index with `routed_at`), `routed_at` timestamptz, `accepted_at` timestamptz NULL, `refusal` text NULL (an operation error code; never with `accepted_at`) | an instruction of a child that runs on another device than its parent (ADR-631 section 7, `agent_hub.operations.remote`): its `subagent.request` (written with the child) and every `subagent.instruct` / `subagent.stop` the parent's device routed (outbox item `child_prompt`); `accepted_at` when the child's device accepted it (a stop: when the hub stopped the child), `refusal` the code with which it refused it for good; the hub deletes no row (E-66): a row goes only with its operation or session (cascade); an instruction the child's device refused for good (step `refused`) stays stored with its code, and a refused `subagent.instruct` is listed in `remote_children[].refused` until the parent's device completed the operation |
| `child_jobs` (migration `0104_child_prompts`) | `id` uuid PK, `session_id` uuid → `session` on delete cascade (unique where `ended_at` IS NULL; index with `reported_at`), `reported_at` timestamptz (the first running report of the run, kept), `ended_at` timestamptz NULL | one run of jobs in the work VMs of a child on another device than its parent, as its device reports it (`jobs` of its `session_transition`, ADR-631 section 5): opened by the first report that a job runs, ended (`ended_at`) by the report that none runs; the hub deletes no row (E-66): an ended run stays stored and a new running report opens a new row; a child that has not ended keeps its task on its device with an open run also while idle (`agent_hub.operations.remote.busy`) |
| `dedupe_slot` | (`wg_id`,`epoch`,`tag`) PK, `operation_id`, `expires_at` | slot taken on `accepted`, released on `failed`/`rejected`/`expired` of that operation |

### 2.6 Whiteboards and notifications

| Table | Columns | Notes |
|---|---|---|
| `whiteboard_entry` [P] | `id` PK (= `ref`), `org_id`, `level` CHECK in (`org`,`workgroup`,`task`), `wg_id` NULL, `task_id` NULL, `author_id`, `created_event_id`, `latest_event_id`, `created_at`, `updated_at`, `deleted` bool, `notify` bool | projection of whiteboard events (history = the events) |
| `session_ping` | `id` PK, `session_id`, `kind` CHECK in (`whiteboard.entry`,`subagent.finished`,`operation.finished`), `level` NULL, `ref`, `created_at`, `delivered_at` NULL | durable content-free pings; undelivered rows are returned in `GET /v1/device/state`; set delivered by the outbox audit item `ping.delivered`; the hub writes only `whiteboard.entry` rows (runner pings live in the runner's `ping` table, KOR-07) |
| `notification` | `id` PK, `recipient_id`, `kind` CHECK in (`whiteboard.entry`,`task.idle`,`task.failed`,`task.attention`,`invite.accepted`,`rotation.required`,`agent.account_change`,`org.admitted`,`operator.request`,`device.needed`,`prompt.waiting_for_device`,`support.release`,`support.access`,`support.people`,`subscription.attention`,`task.reply` (ADR-351),`skills.failed` (ADR-433, hub migration `0098_skill_sets`)), `org_id` (NULL only for `agent.account_change`, `operator.request` (ADR-079) and `subscription.attention` (SUB-NEED, hub migration 0052)), `wg_id` NULL, `task_id` NULL, `ref` NULL, `created_at`, `read_at` NULL | content-free |
| `push_key` | `id` PK CHECK = 1, `private_key` (32 bytes), `public_key` (65 bytes), `created_at` | the hub's VAPID key pair (RFC 8292), used for nothing but push; created by the hub on first use, no operator step (rule E-50; hub migration 0067) |
| `push_subscription` | `id` PK, `user_id` → `principal` ON DELETE CASCADE, `endpoint` UNIQUE (at most 2048 bytes), `service` CHECK in (`apple`,`google`,`mozilla`,`microsoft`), `p256dh` (65 bytes), `auth` (16 bytes), `lang` CHECK in (`de`,`en`), `created_at`, `updated_at`, `last_used_at` NULL | one row per browser a user allowed to receive push notifications; stored on the hub, so every device of the user lists and removes every one (rule E-50); at most 20 per user; deleted when the push service answers 404/410 (hub migration 0067) |

### 2.7 Credentials and device requests

| Table | Columns | Notes |
|---|---|---|
| `credential` | `id` PK, `owner_id` (a user, or an organization for a company GitHub account), `owner_kind` CHECK in (`user`,`org`), `kind`, `version` int, `epoch` int, `header_text`, `ct`, `sig`, `created_at`, `updated_at`, `is_primary` bool (KOR-47) | at most one primary record per owner and kind (`UNIQUE (owner_id, kind) WHERE is_primary`), every record of a kind other than `github`, `claude_subscription`, `mailbox` and `personal_rules` primary; several `github` records per owner (GitHub identities, ADR-078), up to 200 `claude_subscription` records per user (KOR-69, hub migration `0033_subscriptions`, ADR-090: further ones never primary; 40 until 2026-12-04), up to 200 `mailbox` records per user (100 until 2026-12-04) (KOR-74, hub migration `0040_mailboxes`, ADR-099: the first one primary, further ones never) and up to 200 `personal_rules` records per user (hub migration `0075_personal_rules_per_workgroup`, ADR-478 §3: the general record primary, a record of one workgroup never), one `dfx_debug` record per user (DBG-01, hub migration `0046_dfx_debug`, ADR-110), one `kas` record per user (the KAS login of `subscriptions mailbox --from-kas`, hub migration `0061_kas_credential`), one `cloudflare_pages` record per user (the Cloudflare Pages token, CFP-01, hub migration `0090_cloudflare_pages_credential`, ADR-524), one `telegram_bot` record per user (the user's Telegram bot of the hosted orchestrator, hub migration `0099_telegram_bot`, which also admits the kind in `credential_notice`; ADR-706), company records only of kind `github` and never primary; on disconnect the live row is deleted (only mutable content table); its metadata stays in `row_history` (E-66, §2.10) and `ct` is never kept, except for a `personal_rules` record (the user's own text, kept sealed); nothing reads the kept row, so the record stays unusable |
| `github_default` | (`scope` CHECK in (`org`,`wg`), `scope_id`) PK, `identity_id` → `credential.id` ON DELETE CASCADE, `set_by`, `set_at` | default GitHub identity of an organization or workgroup (KOR-47); only company records of that organization, for a workgroup one enabled for it, never in a private organization (ADR-113) |
| `github_enablement` | (`identity_id` → `credential.id` ON DELETE CASCADE, `wg_id`) PK, `set_by`, `set_at`; index (`wg_id`) | the workgroups of its organization a company GitHub record is enabled for (ADR-113, hub migration 0060): only there may a task choose it, a workgroup make it its default and the organization's default act; set by an admin of the owning organization, never in a private organization; the migration enables every record a default or a task choice named |
| `logs_release` | `wg_id` PK, `org_id`, `enabled`, `set_by`, `set_at`; index (`org_id`) | the workgroups whose sessions may query the production logs (ADR-775 §3, hub migration `0106_production_logs`): released while `enabled` is true; an admin of the workgroup's organization switches it on and off, the row stays and names the last change (`set_by`, `set_at`, rule E-66); none by default |
| `log_query` | (`operation_id`, `attempt` 1–4) PK, `org_id`, `wg_id`, `task_id`, `session_id`, `owner_id`, `triggered_by` NULL, `device_id`, `logql` (1–2048), `range_start`, `range_end`, `row_limit` (1–1000), `direction` (`backward`/`forward`), `outcome` NULL (`ok`, `params_invalid`, `upstream_error`, `timeout`), `entries` NULL, `started_at`, `finished_at` NULL; indexes (`wg_id`, `started_at` DESC, `operation_id` DESC), (`owner_id`, `started_at` DESC), (`task_id`, `started_at` DESC), (`started_at`) WHERE unfinished | the hub's record of every attempt of a `loki.query` it ran (ADR-775 §5, hub migration `0106_production_logs`): the query text and metadata, never a line of the result; it counts the bounds (an attempt unfinished after 120 s no longer counts as open); the writer inserts and updates, never deletes |
| `github_app` | `identity_id` PK → `credential.id` ON DELETE CASCADE, `app_id` bigint (> 0), `slug` text (`^[a-z0-9][a-z0-9-]{0,33}$`), `set_by`, `set_at` | the public part of a company GitHub record that holds a GitHub App (ADR-681, hub migration `0080_github_app`): written with the record's `PUT` by an admin of the owning organization, removed by a version without `app` and with the record; never for a personal record or in a private organization; the private key, a JWT or a token never reach the hub |
| `github_hook` | `id` PK, `owner` text (a GitHub login in lower case), `secret` bytea (32 bytes), `created_at`, `created_by`, `retired_at` NULL; index (`owner`, `created_at` DESC) | a GitHub webhook of a GitHub owner (ADR-798 addendum 1, hub migration `0100_github_webhooks`): the hub makes the secret and answers it once to the platform operator; it never reaches a device; a rotation sets `retired_at` of the older hooks a day ahead, retiring sets it now; no row is deleted (E-66); not exported (a restored hub gets new hooks) |
| `github_delivery` | `seq` bigint PK (one above the highest, under a transaction lock), `delivery_id` text UNIQUE (the replay guard), `hook_id`, `event`, `action`, `sent_at`, `received_at`, `epoch` NULL, `sealed` NULL (both or neither; hub migration `0102_github_delivery_sealed`, which dropped the plaintext columns `repo`, `head_sha`, `number`, `state` of `0100_github_webhooks` and rewrote the table, so its files keep none of their values); indexes (`hook_id`, `seq` DESC), (`received_at`) | one verified GitHub delivery, never the payload: its routed fields (repository, head commit, pull request number, state) only sealed for the platform key of `epoch` (`04-crypto.md` §4.15; none kept before the first epoch is certified), so the hub stores no repository, commit or pull request in the clear; append-only (E-66); read by the platform devices' feed `GET /v1/device/github-events`; not exported (no org's data) |
| `github_delivery_count` | (`day`, `outcome` CHECK in (`received`,`refused`), `reason`) PK, `count` | deliveries per UTC day: received by event, refused by reason, for the hub's textfile; not exported |
| `telegram_bot_use` | `id` PK (the row's own ID), `credential_id` (the record's ID, no foreign key; UNIQUE among the rows without `removed_at`: partial index `telegram_bot_use_credential_id_key`), `owner_id` (UNIQUE among the rows without `removed_at`: partial index `telegram_bot_use_owner_id_key`), `bot_id` bigint (UNIQUE among the claimed rows without `removed_at`: partial index `telegram_bot_use_bot_id_key`), `state` CHECK in (`unchecked`,`ok`,`token_revoked`,`conflict`,`unreachable`,`mismatch`), `refused`, `blocked` (counters), `state_at`, `device_id` NULL, `claimed`, `removed_at` NULL (CHECK `telegram_bot_use_removed_unclaimed`: a removed row is never claimed); the writer holds no DELETE right | the plaintext mirror of a user's `telegram_bot` record (ADR-706, hub migration `0099_telegram_bot`): `bot_id` (the token's numeric prefix) sent by the owner's client with the record, so one bot serves one user only once its claim holds: `claimed` is set by the serving device's report `ok` (its `getMe` named the bot with the owner's token; the device of an ended newest main session takes no new claim, a held claim stays) and cleared by `token_revoked` or `mismatch` (a report `ok` naming another bot is stored as `mismatch`), and a `bot_id` another user claims is `409 id_conflict` (`bot_in_use`); a device's write of the record keeps it; the state and counters as the device of the newest main session of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed) reports them (`PUT /v1/device/telegram/{owner}`, `ok` with the `bot_id` its `getMe` confirmed, which must be the stored one); a new version of the record with the same bot written through `PUT /v1/me/credentials/telegram_bot` or the device write of a link sets the state `unchecked` again (with `state_at`, audited as `telegram.status`), while a `CK` rotation (`records.rotate`) keeps the token and the state; the state and counters of the row not removed follow each report (a report naming another bot stores the state `mismatch` and keeps the counters and the `device_id` of the device that counted them; its audit row carries the counters it reported, `reported_refused`, `reported_blocked`), each change of the state, the claim, the reporting device or the counters audited as `telegram.status`; `refused` and `blocked` (0 to `COUNTER_MAX` = 2³¹−1); each change of the counters is audited as well, and every report that replaces the counters or the reporting device names the device and the counters the row held before (`previous_device_id`, `previous_refused`, `previous_blocked`), so every value the counters had at the hub stays in the audit (E-66); the device sends higher counters alone at most once per 300 s (`agent_runner.telegram.forms.COUNTER_WINDOW_S`); a report of any state checked with another record or another version than `credential.version` of the row's record is refused (`409 version_conflict`, `record_outdated`); in `storage/bounds.py` the table is of the kind `entity` (a row for each record and bot a user stored, never removed; not `record`, as the row not removed is updated by the status reports); the hub never deletes a row and never overwrites a row's bot (E-66): deleting the record sets `removed_at` and clears `claimed` (`credentials.records.delete_record`; also when a released orphaned registration takes the user's records, `auth.jobs`, `telegram.store.remove_owner`; the credential row itself goes by the existing delete), another `bot_id` or a removed record's ID written again marks the old row `removed_at` and unclaimed with the state it had and inserts a new row, every read and write sees the rows without `removed_at` only; never the token, an account, a chat or a text |
| `device_request` | `id` PK, `user_id`, `device_id`, `kind` CHECK in (`github.connect`,`claude.login`,`credential.check`,`mailbox.check`,`github.pull_status`, later `vnc.open`, `mac.restore`, `process.profile` and `terminal.attach` of migration `0077_terminal_attach`, ADR-544, and `telegram.link` of migration `0099_telegram_bot`, ADR-706), `state` CHECK in (`pending`,`delivered`,`answered`,`failed`,`expired`), `envelope` text, `org_id` NULL (a `github.connect` for a company account, KOR-47), `slot` NULL (the root's subject, KOR-73, migration `0041_request_slot`: replacement only within one slot), `created_at`, `expires_at` (+15 min; +12 hours for `terminal.attach`; +10 min for `telegram.link`) | |
| `device_response` | (`request_id`,`seq`) PK, `envelope` text, `created_at` | |

### 2.8 Metrics, usage, quotas

| Table | Columns | Notes |
|---|---|---|
| `metric_sample` | (`entity_kind`,`entity_id`,`ts`) PK; `entity_kind` CHECK in (`device`,`vm`,`session`); `device_id`; `cpu_ratio` real (1.0 = one core); `mem_used_bytes`, `mem_limit_bytes`, `disk_used_bytes`, `disk_limit_bytes`, `net_rx_bytes`, `net_tx_bytes` (counters), `uptime_seconds`, `reachable` bool, `state` text (a VM set aside after a failed restart: `broken`), `free_vm_slots` int NULL, `free_mem_bytes` bigint NULL, `cpus` smallint NULL (configured vCPUs of a VM or work VM sample, platform overview `03-api.md` §4.11), the memory inside a VM or work VM (`guest_mem_total_bytes`, `guest_mem_available_bytes`, `mem_reserve_bytes`, `swap_total_bytes` bigint, `mem_psi_{some,full}_avg{10,60}` real, `oom_kills` bigint, `mem_state` text `ok`/`tight`/`full`, `mem_alarms` text[] of `reserve`/`pressure`/`oom`; `08-monitoring.md` §1.1), all NULL for other entities (migration `0072_sample_vm_values`) | raw, 7 h in the live table (HOT-37, ADR-111 §3), then moved to `metric_sample_removed` (§2.10) |
| `metric_rollup` | same key with `ts` = 5-minute bucket; avg and max columns for gauges, last value for counters | 90 days in the live table, then moved to `metric_rollup_removed` (§2.10); built every 5 min |
| `metric_rollup_cursor` | `id` smallint PK (= 1), `received_through` timestamptz, `folded_through` timestamptz NULL | how far the rollup pass looked and how far it folded the totals (`folded_through` NULL before the first fold; migration `0070_task_consumption`) |
| `prompt_steps_by_time` | `only_row` boolean PK (always true), `since` timestamptz | one row, seeded by migration `0083_prompt_steps_by_time` with the time it ran: steps of a main session received from then on deliver only a prompt the hub received before them, earlier steps are counted by number (`agent_hub.sessions.prompts`, 03-api.md section 4.6.4 "Delivered") |
| `metric_total` | (`entity_kind`,`entity_id`) PK, `entity_kind` CHECK in (`session`,`workvm`); `session_id` uuid, `task_id` uuid (indexed); `samples` bigint (≥ 1), `measured_seconds` bigint, `cpu_seconds` bigint, `cpu_core_seconds` double precision NULL, `cpu_peak` real NULL, `mem_seconds` bigint, `mem_byte_seconds` double precision NULL, `mem_peak_bytes` bigint NULL, `first_at`, `last_at` timestamptz, `net_tx_last` bigint NULL (≥ 0) | the CPU and memory of a session or work VM folded from its final rollups by the rollup pass (ADR-477 §2): covered seconds 15 s per sample, at most 300 s per bucket; the integrals are the bucket averages times the seconds they cover; NULL = never measured. A work VM belongs to the session of its newest raw sample. `net_tx_last`: the newest egress counter folded, where the next fold's egress continues (ADR-477 §7). Kept after the rollups (migration `0070_task_consumption`) |
| `device_load` | (`device_id`,`measured_at`) PK; `device_id` → `device` (no ON DELETE CASCADE); `measured_at` timestamptz (the hub's clock at the receipt of the heartbeat); `cpu_use_pct`, `memory_use_pct`, `score` smallint, each CHECK 0-100 | the load measurements of the devices (rule E-71, ADR-819 §3, hub migration `20261210092700_device_load`): one row per heartbeat that carries a measurement - the regular heartbeat every 15 s per online device (an early heartbeat and the later frames of a split one carry none), 5 760 rows per device and day, about 2.1 million per device and year -, with the score the hub computed (`agent_hub.scheduler.core.score`: the larger of the two percentages). **Append-only** (E-66): the writer holds SELECT and INSERT only, triggers refuse UPDATE, DELETE and TRUNCATE, no job prunes, rolls up or replaces a row, and a measurement at a time the history already holds stays as it is. Kept without a bound by decision (`agent_hub/storage/bounds.py`); exported by the backup. It starts empty: the order it replaces (ADR-626) stored no figure. Not the monitoring series: `metric_sample` keeps its `cpu_ratio` (a 1-second sample for the charts, sent through the outbox, pruned and rolled up) with its formula and its values untouched |
| `device_vm_queue` | `device_id` PK → `device` ON DELETE CASCADE, `ts`, `counts` jsonb (object), `entries` jsonb (array) | the newest VM start queue of each device (VM-QUEUE, hub migration `0068_device_vm_queue`, `08-monitoring.md` §4.2): what its newest device sample with `vm_queue` reported – the waiting VM starts per kind and the oldest 100 with kind, task, requested size, since and reason; an older sample never replaces it; a replaced queue is kept in `row_history` (§2.10); exported since E-66, only for the devices the organization owns and only with the entries that name its own tasks |
| `usage_counter` | `session_id` PK, `requests`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `thinking_tokens`, `cost_micro_usd` bigint, `cost_basis` CHECK in (`provider`,`list_price`,`subscription_equivalent`), `context_used_tokens`, `context_window_tokens`, `last_provider` text NULL, `updated_at` | |
| `usage_model_counter` | (`session_id`,`model_id`) PK, `model_id` text (1–200 characters), `requests`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `thinking_tokens`, `cost_micro_usd` bigint (≥ 0, default 0) | the `usage_counter` counters per session and model (ADR-477 §1): the `usage` item adds its delta to the item's `model`, else the session's `model_id`, no row without either; migration `0070_task_consumption` took the existing counters over with the session's model |
| `market_price` | `id` bigint PK (≥ 1); `resource` CHECK in (`vcpu`,`memory`,`disk`,`egress`,`mac`), `unit` CHECK in (`vcpu_hour`,`gib_hour`,`gib_month`,`gib`,`hour`; one per resource), `price_pico_usd` bigint (the USD price × 10¹², exact; 0–10¹⁵), `provider` (1–200), `product` (1–500), `region` (1–200), `price_page` (the provider's price list, `https://`, ≤ 2000), `read_on` date, `valid_from`, `created_at` timestamptz; UNIQUE (`resource`,`valid_from`) | the market prices of the USD equivalent (ADR-477 §7), each with its source; append-only (the writer may only insert); a price applies from `valid_from` on. Migration `0070_task_consumption` brings the vCPU, memory, disk and egress prices of Google Cloud and the dedicated Mac price of AWS, read on 2026-12-02; the operator adds further ones (`agent-hub consumption price add`) |
| `reservation_counter` | (`session_id`,`vm_id`,`resource`,`price_id`) PK; `vm_id` text (1–63), `vm_kind` CHECK in (`session`,`work`,`ci`,`mac`), `resource` CHECK in (`held`,`vcpu`,`memory`,`disk`,`mac`,`egress`), `price_id` bigint (≥ 0; 0: no price in force), `quantity` bigint (≥ 0, default 0) | the capacity a VM reserved for a session over the time it was held (ADR-477 §7), from the `runtime` items of every device: `held` ms, vCPU-ms, MiB-ms, GiB-ms of disk, ms of a Mac, per market price in force at its time; and the network egress of a session or work VM in bytes (`egress`, `vm_id` the entity), which the rollup pass adds as it folds the final buckets, at the price in force at each bucket's start (migration `0070_task_consumption`) |
| `quota_snapshot` | (`owner_id`,`window`) PK, `used_percent` real, `resets_at`, `severity` NULL, `fetched_at`, `device_id` | windows `five_hour`, `seven_day`, `weekly:<model>`; an `unavailable` report of the polling device deletes the owner's rows fetched at or before it (KOR-05) |
| `subscription_use` | `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `pool` bool, `orgs` jsonb (array of organization IDs), `set_at` | the plaintext mirror of a further subscription's sealed use (KOR-69, hub migration 0034, ADR-090 §3), sent by the owner's client; the one rule of the list and the placement reads it (`agent_hub.subscriptions.shared.released_in`, ADR-788: an organization counts while the owner is an active member of it, the pool with the role `operator` and the log's grant): which other users see the subscription under `shared` of `GET /v1/me/subscriptions` and its history (ADR-703 §1) and which devices hear of it, each row with the organizations it is released for (`device/state` `subscriptions.shared`); the runner uses it only for those and only while the sealed use allows them as well |
| `subscription_usage` | (`credential_id` → `credential` ON DELETE CASCADE, `slot`, `user_id`, `session_id`) PK, `owner_id`, `org_id`, `requests`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens` (bigint ≥ 0); indexes (`user_id`, `slot`), (`owner_id`), (`session_id`) (hub migration `0078_subscription_usage_session`) | the tokens of each person on each Claude subscription per five-minute slot and session (KOR-75, hub migration 0042, ADR-103 §1): added from `usage` items with `subscription_id`, kept only when the record may serve the session; the person is `triggered_by` (a prompt author of the task) or the session's owner; counts only, no content. Read per session as well (ADR-103 §5): `GET /v1/sessions/{session}`, the session rows of `GET /v1/tasks/{task}/consumption` and `by_session` of `GET /v1/me/subscriptions/usage` sum the rows of a session per record; the runner names the record of a pool session also after its binding was dropped (the stored `model_label`/`model_key`, runner migration `0068_session_model_label`), so its last requests are kept too |
| `mailbox_use` | `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `wgs` jsonb (non-empty array of workgroup IDs), `set_at` | the plaintext mirror of a mailbox's sealed release (KOR-74, hub migration 0040, ADR-099 §3), sent by the owner's client; it only decides which mailboxes a device is answered for a workgroup (`GET /v1/device/mailboxes`), the runner acts on the sealed release |
| `personal_rules_use` | `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `wg_id`, `set_at`; UNIQUE (`owner_id`, `wg_id`) | the plaintext mirror of the workgroup sealed in a user's `personal_rules` record of one workgroup (hub migration `0075_personal_rules_per_workgroup`, ADR-478 §3), sent by the owner's client; it keeps one record per user and workgroup and decides which record a device is answered for a workgroup (`GET /v1/device/personal-rules/{owner}`), the runner acts on the sealed `wg`; the general record (primary) has no row |
| `subscription_quota` | `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `windows` jsonb NULL, `unreadable` bool (= `windows IS NULL`), `fetched_at`, `device_id` | the newest reading of each further Claude subscription (KOR-69, hub migration 0033, ADR-090 §4; the primary record keeps `quota_snapshot`) |
| `subscription_need` | `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `cause` CHECK in (`token_expiring`,`token_expired`,`token_refused`,`renewal_failed`), `blocker` NULL CHECK in (`mailbox_missing`,`human_check`,`login_failed`,`manual`), `since`, `fetched_at` (`since <= fetched_at`), `device_id` | what a subscription (a further one or the primary record) needs before it can be measured again, as the measuring device reports it (`quota.need`, SUB-NEED, hub migration 0052, 05-runner.md §10.6a): `since` stays while the row exists, a newer reading without need removes it, it never expires; a new `blocker` notifies the owner (`subscription.attention`) |
| `subscription_account` | `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `account_ref` text NULL (hex SHA-256 of `claude-account:` and the provider's account UUID), `seen_at`, `source` (`upload`, `measured`) | the account behind each Claude subscription record as the uploading tool or the measuring device named it, the newer naming wins (HOT-39, hub migration 0047, ADR-081 §8): an own subscription whose account is a subscription of one of its owner's organizations is refused, skipped and marked |
| `quota_limit` | `owner_id` PK, `at`, `until` NULL, `readable` bool, `device_id`, `fetched_at` | the latest observed limit of an owner's own subscription (`quota.limited`, ADR-081 §6, KOR-50) |
| `operator_quota` | `device_id` PK, `at`, `snapshot` jsonb (array), `received_at` | the newest `operator_quota` snapshot of a platform device (file names, states, windows; never a token) |
| `subscription_sample` | (`credential_id` → `credential` ON DELETE CASCADE, `bucket`) PK, `owner_id`, `at` (`bucket <= at`), `reading` jsonb, `state` jsonb, `fable_state` jsonb; indexes (`owner_id`, `bucket`), (`bucket`) | the course of the readings of every Claude subscription record, primary and further (SUB-HISTORY, hub migration 0062_subscription_history, ADR-091 §3c): per 5-minute bucket of the measurement time the newest measurement – the reading and the states as `GET /v1/me/subscriptions` gives them at its time; read for 90 days (job `subscriptions.prune_history`, which since E-66 keeps the older samples in `row_history`, §2.10; the newest sample of each record stays whatever its age); the hub computes the chart "net free" of `GET /v1/me/subscriptions/summary` from it (ADR-091 §3e) |
| `operator_sample` | (`device_id`, `label`, `bucket`) PK, `at` (`bucket <= at`), `entry` jsonb; index (`bucket`) | the same per token file of a platform device: its snapshot entry with its windows at its read, from which the course of `GET /v1/me/subscriptions/summary` computes its entry of `GET /v1/orgs/{org}/quotas` then and after each later reset (an entry stored before as that computed entry is read back by `fable_floor`) (SUB-HISTORY, hub migration 0062_subscription_history); read for 90 days, older ones kept in `row_history` (§2.10), the newest sample of each file a device lists now whatever its age |
| `dfx_issuer` | `device_id` PK, `announced_at` | platform devices that announced a management key (`dfx_key_state`, ADR-081 §7); target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62), P3): only central executors announce it, never a runner device |
| `central_certificate` | PK (`device_id`, `seq`), `seq` bigint ≥ 0, `sig` bytea (64 bytes), `created_at`; writer grants SELECT, INSERT (hub migration `20261210111730_central_executor`) | the root-signed central certificates of central executors (ADR-538 §1, step P1; 04-crypto.md §4.15a): every certificate is kept, one row per device and `seq`, nothing is changed or deleted (E-66); only the newest of a device (its highest `seq`) counts, a certificate with a higher `seq` takes the place of the older ones; it is valid while the device's certification in the verified platform log lies at or before `seq` and has not ended (`agent_hub.central.store`); hub-wide, every org export carries it completely |
| `dfx_key` | `request_id` PK, `org_id`, `device_id`, `requested_at`, `issuer_device_id` NULL, `key_ref` NULL UNIQUE, `envelope` NULL (ciphertext to the org device), `issued_at` NULL, `booked_micro_usd` bigint ≥ 0, `booked_at` NULL, `revoked_at` NULL, `closed_at` NULL | one live key per org device and organization; the highest cumulative provider spend booked (`12-billing.md` §3) |
| `dfx_key_cost` | (`device_id`,`session_id`) PK, `org_id`, `cost_micro_usd` | provider cost the sessions of an org device reported on its key since the last booking (weights of the split) |
| `ui_health_daily` | (`day` date,`version`,`view`) PK; `reports`, `blocks`, `blocked_ms` bigint; `max_bucket` smallint | anonymous UI health counters of the web clients (`POST /v1/telemetry/ui`, ADR-086 §5, KOR-35): per UTC day, client version and view type (closed list `contracts/enums/ui-views.json`); no user, org, device, address or object ID; only the version the hub serves by name, others count as `other`; kept (E-66; the former 90-day purge job is removed, and the trigger `ui_health_daily_kept` turns a delete into nothing); hub-wide (`08-monitoring.md` §6.1), so every org export carries all rows |

CPU health (CPU-HEALTH, hub migration `20261210090918_cpu_health`): `metric_sample` also holds, for a workgroup VM and
a work VM, what the runner measured inside the guest - `cpu_busy_ratio` (real, 0..1), for a work VM
`cpu_job_busy_ratio` (real, 0..1: the busy share of its job limit, vCPUs - 1), `cpu_psi_some_avg10` (real, percent
0..100), `cpu_psi_some_total_usec` (counter), `load1` (real) and `cpu_probe` (`ok`, `unavailable`: no value at all;
NULL for the other kinds and older runners). `metric_rollup` keeps the CPU gauges as avg/max and the stall time as
the newest value. The same migration
makes the memory inside a VM or work VM (`0072_sample_vm_values`, `08-monitoring.md` §1.1) a series with the rollups'
90 days: `metric_rollup` keeps `guest_mem_total_bytes`, `guest_mem_available_bytes`, `swap_total_bytes` (bigint) and
`mem_psi_{some,full}_avg{10,60}` (real, percent 0..100) as `_avg`/`_max` and `oom_kills` as the newest value; the
reserve, `mem_state` and `mem_alarms` stay in the raw samples only (judgements of one sample, no series).

`job_memory` (JOB-TIMELINE, same migration; (`device_id`, `job_id`) PK; `run_id` `tr-…` NULL, `workvm_id`,
`session_id`, `started_at`, `ended_at`, `interval_ms`, `step_ms`, `peak_bytes` NULL, `oom_kills` NULL, `samples` jsonb
`[[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]]` with the memory pressures in
percent 0..100, `received_at`) is the memory and CPU timeline of one ended job of a work VM, kept (E-66: the writer
may only read and insert; 08-monitoring.md section 4.1).

### 2.9 Audit and read log

| Table | Columns | Notes |
|---|---|---|
| `audit` [AO] | `seq` bigint PK (gapless, assigned under advisory lock `742180101`), `at`, `actor_id` NULL, `actor_kind` CHECK in (`user`,`device`,`session`,`hub`,`operator`,`anonymous`,`main_agent`,`subagent`) (`session` is no longer written; `main_agent`/`subagent`: ADR-095 §4), `action` text, `result` CHECK in (`ok`,`denied`,`rejected`,`duplicate`,`failed`), `org_id`, `wg_id`, `task_id`, `session_id`, `device_id`, `target_kind`, `target_id`, `detail` jsonb, `event_id` NULL, `prev_hash` text, `hash` text, `agent_id` NULL (KOR-24: the agent whose request wrote the row; part of the hashed row only when set), `on_behalf_of` NULL (KOR-52: the person a `main_agent`/`subagent` actor acted for; part of the hashed row only when set) | `hash = sha256_hex("agent-audit-v1\n" ‖ seq ‖ "\n" ‖ canonical(row without hash fields) ‖ "\n" ‖ (prev_hash or "-"))` |
| `audit_checkpoint` [AO] | (`hub_key_id`,`seq`) PK, `hash`, `published_at`, `signature` | hourly, text `agent-audit-head-v1\n<key>\n<seq>\n<hash>\n<time>` signed with the hub key (format of `record/checkpoint.py`) |

`action` values (closed list, `contracts/enums/audit-actions.json`; the subset runners may send via the outbox is `contracts/enums/outbox-audit-actions.json`, `03-api.md` §6.1): authentication (`auth.register`, `auth.login`,
`auth.recovery` (detail `step`: `begin`, `finish`, `rotate`, `rotate_begin`, `passkey_add` – the passkey proof that opened the addition of a further passkey, target the confirming passkey), `auth.passkey_add`, `auth.passkey_remove`, `auth.session_end`, `auth.session_renew` (rule E-40, ADR-102), `auth.refused`), invitations,
log appends (`log.<type>`), `event.append`, `task.create`, `task.close`, `session.<state>`, `session.control`,
`operation.<state>`, `credential.put`, `credential.delete`, `device_request.<state>`, `device.enroll`,
`device.certify`, `device.connect`, `device.disconnect`, `device.pause` and `device.resume {since}` (a platform operator
closed a device for new sessions or opened it again, ADR-075 addendum 11; the reason stays on the device row),
`whiteboard.notify`, `ping.delivered`,
`hook.denied` (metadata only: session, tool name), `request.refused`, `request.write`, `audit.repeat` (ADR-072), `event.append_batch` (the session's own events of one session and scope, summarised by the audit job; `event_audit_cover` (`scope_id` PK, `covered_seq`) keeps its progress, migration 0012), `session.prompt_refused`, `model.provider_outside_allowlist`, `runner.inbound_rejected`, `runner.log_rollback`, `runner.log_fork`, `runner.alert`, `runner.task_wiped {rows,entries,bytes,guest,guest_left,attempts,reason}` (ADR-776: a device wiped a closed task, result `ok`, or an attempt failed, result `failed`; counts and a closed code only), context checkpoints (ADR-072: `session.context_saved {chunks,size,pruned}` and `session.context_refused {reason,scope,limit,used,requested,declared?}` (`declared`: the object size the chunk declared, ADR-111 addendum "a refused checkpoint stores nothing") written by the hub for a commit and for a chunk refused for a quota, `session.context_restored {object_id,workspace,stale}` and `session.context_fallback {reason}` sent by the runner), `platform.<entry type>`, `read.<resource>` (every authenticated read endpoint and
every session platform read reported by a runner). `detail` schemas per action list only metadata fields.

### 2.10 Kept history (E-66)

Rule [E-66](../KONZEPT.md#e-66): the hub does not delete data it received (principle 6). Migrations
`20261210092540_row_history` and `20261210092541_removed_archives`; [ADR-111](../adr/111-bounded-hub-storage.md) §7. The live tables keep
every column, index and grant. The keep tables are append-only like `event` (`hub.refuse_change()` BEFORE UPDATE OR
DELETE and BEFORE TRUNCATE, `ENABLE ALWAYS`, so also for the owner and under `session_replication_role = replica`);
PUBLIC is revoked and the writer holds **only `SELECT`** on them: only the triggers write, through `SECURITY DEFINER`
functions with `search_path = pg_catalog, pg_temp`, so the hub code can neither write nor forge a kept row. No API and
no reader reads them. `agent_hub.storage.history` lists them (`KEEP_TABLES`). The keep triggers (`<table>_history`,
`<table>_removed`) are ordinary triggers and do not fire under `session_replication_role = replica`; no hub code sets
it (only the `ENABLE ALWAYS` refusal of a change to a keep table fires there too).

**Pattern H – `row_history`** (migration `20261210092540_row_history`):

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK, default `gen_random_uuid()` | |
| `table_name` | text NOT NULL | the live table (`TG_TABLE_NAME`) |
| `op` | text NOT NULL CHECK in (`update`,`delete`) | |
| `row_key` | jsonb NOT NULL | the key columns of the old row |
| `old_values` | jsonb NOT NULL | a delete: the whole old row; an update: only the watched columns that changed; never an excluded column; a digested column as `<column>_sha256` |
| `sel_kind` | text NOT NULL CHECK in (`org`,`wg`,`user`,`device`,`task`,`session`,`hub`,`none`) | the export scope of the row (`agent_hub.backup.tables`); `none`: no owner, in no export (KONZEPT part D, E-66 (f)) |
| `sel_id` | uuid NULL | the ID of that scope; NULL for `hub` |
| `changed_at` | timestamptz NOT NULL, default `clock_timestamp()` | |
| `xact` | bigint NOT NULL, default `txid_current()` | the transaction that changed the row |

Indexes `row_history_table` (`table_name`,`changed_at`), `row_history_sel` (`sel_kind`,`sel_id`) and
`row_history_credential` (`(row_key->>'id')`) WHERE `table_name = 'credential' AND op = 'delete'` (the kept delete
row of a credential record, through which a cascade child finds the record's owner). Each table of `HISTORY` has an
AFTER trigger `<table>_history` (`UPDATE OR DELETE`; `device_presence` only `UPDATE`, as `0095_device_presence_kept`
keeps the row itself; `credential` BEFORE `UPDATE OR DELETE`, so its history row exists before the cascade removes
its children) that runs `hub.keep_row()` with six comma-separated arguments: 0 the selection kinds (a kind,
`=<column>` for the kind in that column with `cred` → the owner (`org` or `user`) and `platform` → `hub`, `owner` for
`org` when the ID is an organization's, else `user`, or `credential` for the owner of the credential record the ID
names - from the live record, or from the record's kept delete row when a cascade of that delete removes the row),
1 their columns (the first with a value wins; read from the **old** row, so an update is selected by the scope the
row had), 2 the key columns, 3 the excluded columns (secrets, never written), 4 the watched columns (an update writes a
row only when one of them changed; empty: every column), 5 the digested columns. Selections of note: `notification`
by its `org_id`, else (an account notification) by its recipient; `github_app` by the owner of its credential record;
`key_wrap` and `scope_epoch` of scope `cred` by their owner. Tables with two triggers: `credential`
(`credential_history_rules` for `personal_rules`, kept whole and sealed; `credential_history` for every other kind,
without `ct`) and `device` (`device_history`; `device_history_platform` for a platform device,
whose `kem_pub`, `sig_pub`, `state` and `certified_seq` are not watched because the platform log keeps them).
`scope_epoch` is kept for `scope = 'cred'` only.

The tables of `HISTORY`, with excluded (–), watched (w) and digested (#) columns where there are any: `quota_snapshot`
(w `used_percent`, `resets_at`, `severity`), `quota_unreadable`, `quota_limit` (w `until`, `readable`),
`operator_quota` (w `snapshot`), `subscription_quota` (w `windows`, `unreadable`), `subscription_use`,
`subscription_account` (w `account_ref`, `source`), `subscription_need` (w `cause`, `blocker`, `device_id`),
`subscription_usage` (w `owner_id`, `org_id`: an update only adds to the counters), `subscription_sample`,
`operator_sample`, `device_vm_queue` (w `counts`, `entries`), `device_presence` (w `hub_instance`, `connected_at`,
`inbox_drained`, `disconnected_at`), `charge_pending`, `dfx_key_cost` (w `cost_micro_usd`), `usage_counter`
(w `cost_basis`, `last_provider`, `context_window_tokens`, `context_used_tokens`), `principal`, `user_identity`,
`user_settings`, `identity_bundle` (– `ct`), `passkey` (w `public_key`, `transports`, `prf_seen`, `removed_at`),
`browser_session`, `ceremony` (– `challenge`, `hub_value`), `agent` (– `bundle_ct`, `user_ct`, `handover_ct`,
`handover_sig`, `claim_hash`, `nonce`; w every other column but `last_used_at`), `scope_epoch`, `key_wrap` (– `wrap`),
`platform_cred_wrap` (– `wrap`), `credential`, `credential_notice`, `notification`, `push_subscription` (– `p256dh`,
`auth`; w `user_id`, `endpoint`, `service`, `lang`; # `endpoint`, kept as `endpoint_sha256`), `invite`
(– `package_ct`), `mailbox_use`, `personal_rules_use`, `github_app`, `github_default`, `github_enablement`,
`agent_profile`, `dfx_issuer`, `dfx_key` (– `envelope`), `device` (w every column but its key, `updated_at`,
`enrolled_at`, `load_score` and `load_measured_at`: those two are a copy of the newest row of `device_load` [AO]), `vm` (every column, also a `SET NULL` by a foreign key), `session` (w the placement: `device_id`,
`vm_id`, `estimate_ms`, `placed_at`, `wait_until`, `wait_at`, `github_wait_until`, `github_wait_at`, `not_before`; and the newest release mark of `0103_task_move_marks`:
`release_requested_at`, `release_closed_at`, `release_target`, `release_cut`, `release_event_id`, `release_outcome`,
`release_need_mib`, whose every step `session_release` [AO] also holds; and the newest outside claim of
`0108_outside_claims`: `outside_claimed_at`, `outside_claim_position`, which a new claim replaces and a later
transition clears), `task` (update only, w `moved_at`,
`move_after_turn`: the move marks of `0103_task_move_marks`; a task is never deleted),
`wg_placement`, `wg_vm_policy`, `logs_release` (a switch of the production-log release overwrites `enabled`, `set_by`,
`set_at`; `0106_production_logs`), `task_mode` (w `reason`, `driver_state`), `task_link`, `hosted_orchestrator`,
`hosted_orchestrator_task`, `prompt_withdrawal`, `pr_link` (also its `linked_by`), `pr_link_watch` (w `state`,
`conflict_key`, `conflict_since`, `told_key`, `told_at`, `told_session_id`), `pr_link_notice`, `pr_involvement`,
`community_member` (w `muted_at`, `muted_by`), `community_moderator`, `community_request` (– `wrap`, `wrap_sig`: the
columns the hub sets to NULL).

**Pattern A – `<table>_removed`** (migration `20261210092541_removed_archives`) for `context_object`, `context_chunk`,
`attachment_object`, `attachment_chunk`, `outbox_receipt`, `metric_sample`, `metric_rollup` (`ARCHIVED`): the live
columns with the same names and types, every one nullable, without foreign keys or checks (a row is kept as it was),
plus `removed_seq` bigint `GENERATED ALWAYS AS IDENTITY` PRIMARY KEY (the order of removal) and `removed_at`
timestamptz NOT NULL default `now()`. The AFTER DELETE trigger `<table>_removed` on the live table runs the function
`hub.<table>_removed()` and copies every deleted row - by a retention job (`storage.context_retention`, the bounds of
`AGENT_HUB_CONTEXT_KEEP` / `AGENT_HUB_LOG_KEEP` at a commit, `contexts.expire`, `attachments.expire`,
`outbox.prune_receipts`, the rollup pass), by the previous hub code or by `ON DELETE CASCADE`. The index
`<table>_removed_export` is the export key (`org_id` of the objects, `object_id` of the chunks, `device_id` of
receipts, samples and rollups). The bounds of the live tables bound what readers load, not what is stored.

`request_nonce_removed` (same migration): `removed_seq` bigint `GENERATED ALWAYS AS IDENTITY` PRIMARY KEY,
`removed_at` timestamptz NOT NULL default `now()`, `key_id` text NULL, `nonce` text NULL, `seen_at` timestamptz NULL,
`owner_kind` text NULL, `owner_id` uuid NULL; index `request_nonce_removed_export` (`owner_kind`, `owner_id`); AFTER DELETE trigger `request_nonce_removed`, append-only, writer
`SELECT` only. The cleanup on every insert and the job `request_nonce.purge` move the nonces older than 600 s here; the
replay check reads only the live `request_nonce`. Live and archived nonces are exported by the owner of its key (`NONCE_ROWS`): a `device.` key with its device's org, an `agent.` or `session.` key with the orgs of its user (from the live tables or their kept delete rows; an `agent.` key without a user with its session's org), `platform-root` hub-wide; the key is compared in lower case; a key without any owner or of no known form (a `device.` key without 32 hex digits) gets `owner_kind` `none` and goes into no export.

**`ui_health_daily`**: the purge job is gone; the trigger `ui_health_daily_kept` (BEFORE DELETE, `hub.keep_in_place()`)
turns a delete of the previous hub code into nothing.

**`EXEMPT`** – tables without a copy, each with its class and reason in `agent_hub.storage.history` (the classes
`CLASSES`; the reasons for the owner are recorded under [KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen)):

| Class | Meaning | Tables |
|---|---|---|
| `3a` | a secret | `push_key` |
| `3b` | a privacy promise | `community_message` (ADR-069: a deletion erases the content; the row with author, times and who deleted it stays; the owner decides) |
| `E-46` | screen content | `browser_live`, `event_pruned` (the counts of removed terminal and browser events; only grows) |
| `3c` | derived at runtime, the information is elsewhere | `browser_watch` (audit `read.stream.browser`), `schema_version`, `dedupe_slot` (the operation keeps `dedupe_epoch`, `dedupe_tag` and `operation_transition`), `task_attention` |
| `projection` | rebuilt from an append-only log | `org` (also `platform_access_grant`), `org_member`, `org_device`, `wg`, `wg_access`, `wg_device`, `support_release` (from `membership_entry`); `support_person`, `platform_role`, `platform_policy` (from `platform_entry`); `whiteboard_entry` (from the events) |
| `seeded` | a migration seeds it; the restore replaces the seeded row | `metric_rollup_cursor`, `prompt_steps_by_time`, `market_price` |
| `cursor` | a position | `event_audit_cover`, `scope_head`, `device_stream`, `task_counter` |
| `additive` | an update only adds | `usage_daily`, `usage_model_counter`, `reservation_counter`, `metric_total`, `charge_daily`, `charge_person_daily` (every charge is in `charge`), `credit_account` (every booking is in `credit_entry`), `ui_health_daily`, `github_delivery_count` (`0100_github_webhooks`) |
| `kept` | the hub never deletes or overwrites the row | `operation` (`executor_id` set once with the decision, `20261210111730_central_executor`), `session_ping`, `device_request`, `device_response`, `device_enrollment`, `context_start_failure`, `community_epoch`, `community_wrap`, `community_reject`, `platform_key`, `platform_key_wrap`, `support_access`, `task_pin` (an unpin sets `unpinned_at`, pinning again adds a row; not append-only, `0096_task_pins`), `telegram_bot_use` (a removed or replaced bot keeps its row with `removed_at`; every change of state, claim, device or counters is audited as `telegram.status` with the values it replaced; `0099_telegram_bot`), `github_hook` (`retired_at` is set by a retire or a rotation, both audited; `0100_github_webhooks`), `github_delivery` (the writer may only insert; `0100_github_webhooks`), `child_prompt` (`accepted_at` or `refusal` set once, `0104_child_prompts`), `child_jobs` (`ended_at` set once, a new run adds a row, `0104_child_prompts`), `ci_handover` (the state only moves forward, `started_at`, the outcome and the cancel set once, every step of a device audited; `0105_handed_runs`), `central_certificate` (the writer may only insert, a new certificate adds a row; `20261210111730_central_executor`), `log_query` (`outcome`, `entries`, `finished_at` set once when the query ends, every attempt audited as `loki.read`; `0106_production_logs`), `job_memory` (the writer may only read and insert, a repeated item of the same job changes nothing, no job prunes a row; `20261210090918_cpu_health`) |

Every other table is append-only ([AO]). The catalog test `tests/platform/hub/storage/test_history.py` compares
`HISTORY`, `ARCHIVED`, `EXEMPT` and the append-only tables with the migrated schema and its triggers, and its static
guard fails for a `DELETE FROM hub.<t>`, an `ON CONFLICT … DO UPDATE` or a `SET <col> = NULL` in `src/agent_hub`
whose table none of them covers, and refuses a `DELETE` or `SET <col> = NULL` on a table of the classes `kept` and
`additive`. Outside the tables: the content of deleted community messages and the stored
recordings of rule [E-46](../KONZEPT.md#e-46) (`hub.prune_terminal`, `hub.prune_browser`; the owner decides between
E-46 and E-66), refused `session.terminal` events and the intermediate frames of the live browser in memory, the reset
of an expired agent handover (a secret), the restore (it writes only into an empty database; its one `DELETE` removes
seeded rows) and the one-time data changes of the past migrations 0022, 0054, 0065, 0076, 0089, 0092 and `0102_github_delivery_sealed` (it drops plaintext columns `04-crypto.md` §7 does not allow the hub).

**Export** (`agent_hub.backup.tables`): every keep table is in the backup; `request_nonce` and
`request_nonce_removed` by the owner of their key (`NONCE_ROWS`); `ceremony` for the org's users (without a user:
its pairing's user or session, the org of its invitation, a platform invitation's hub-wide, else no export) without its
secrets (zero challenge, zero placeholder `hub_value`, `expires_at` at most the export time); `device_presence` ended at the export at the latest and without
`inbox_drained` (NULL; a platform device's drained workgroups belong to several orgs, its row is in each of their
exports, the restore compares them, and the column is read only while a connection lasts), its kept rows without that
key in `old_values`. A `row_history` row
takes its owner from the old row, else from the new one (a confirmed pairing belongs to its new user); `hub` only
where the trigger names a hub-wide table; a row without any owner is stored with kind `none` and goes into no export
(KONZEPT part D, E-66 (f)). `row_history` rows go to the export of the
scope they name (org, its workgroups, users, devices, tasks and sessions); rows of kind `hub` (the hub-wide tables:
the community, the platform's invitations) go into every export. The history of a VM start queue follows its live
rule: only the queues of devices the organization owns, with only the entries that name the organization's own tasks.
The archives follow their live tables (objects by `org_id`, chunks by their archived object, receipts, samples and
rollups by device). The restore
inserts tables with an identity column (`removed_seq`) with `OVERRIDING SYSTEM VALUE`, keeping the exported numbers,
and moves the column's sequence past the highest (`setval`).

## 3. Event log format

- Wire and storage format of one event: `04-crypto.md` §4.3. The hub stores `header_text` exactly as received
  (canonical) plus extracted columns; `ct` and `sig` as bytes.
- Order: `scope_seq` per scope (org or workgroup), gapless, assigned at receipt. Readers keep one cursor per
  scope. There is no global order across scopes; UIs merge by `(ts, scope_seq)`.
- Event bodies per kind: `03-api.md` §10 and `contracts/events/<kind>.json`.
- Export/backup: `agent-hub export --org <id>` writes JSON Lines `agent-hub-export-v1` (header line, log
  entries, wraps, events, credentials metadata, signed trailer) with the export writer form of `record/export.py`;
  restore is into an empty database only. Besides every row of the org and of its principals, each org export
  holds the hub-wide single chains complete – platform log and the whole audit chain with checkpoints, including
  other orgs' entries – so it is an operator backup, not an org data takeout (DR-01 decision 1,
  `runbooks/export-restore.md`). Required for disaster recovery tests (`07-testing.md` §5.6).

## 4. Runner store (PostgreSQL schema `runner`, local cluster)

Cluster managed like `agent_cli.pg` (loopback only, own port in `$AGENT_RUNNER_HOME/pg/port`), except that it accepts
only the role `agent` with the cluster's own password (`scram-sha-256`, password file `$AGENT_RUNNER_HOME/pg/pgpass`,
`05-runner.md` §1.4).
Identity is kept outside the database in `$AGENT_RUNNER_HOME/device.json` (`device_id`, `kind`, `hub_url`,
`hub_key`, `enrolled_at`) and `$AGENT_RUNNER_HOME/keys/device.key` (`{"kem","sig","v":1}`, 0600) so a database
wipe never changes the identity (legacy rule).

| Table | Columns | Notes |
|---|---|---|
| `scope_key` | (`scope`,`scope_id`,`epoch`) PK, `scope` CHECK in (`org`,`wg`,`cred`,`platform`), `key_ct` bytea (AES-GCM under the storage key), `source` CHECK in (`package`,`wrap`,`former_agent`,`platform`), `created_at`, `wrapped_by` uuid NULL, `wrapper_seq` bigint NULL (both set or both NULL) | `wrapped_by`, `wrapper_seq`: the platform device that sealed a user's `CK` for the platform key and the platform-log `seq` of its certification (scope `cred`, source `platform` only; the device drops the key once that certification is no longer valid, also after a new certification of the same device, ADR-470, runner migration `0065_scope_key_wrapper`, which deletes such keys stored before it so that they are taken again with their wrapper) |
| `log_entry` | (`org_id`,`seq`) PK, `entry_text`, `entry_hash` | verified copy; `log_head` (`org_id` PK, `seq`, `hash`) |
| `platform_log_entry` | `seq` PK, `entry_text`, `entry_hash` | |
| `outbox` | `origin_seq` bigint PK (gapless, `pg_advisory_xact_lock(742180201)` + `MAX+1`), `item_kind` CHECK in (`event`,`session_transition`,`vm_state`,`operation_transition`,`usage`,`quota`,`metrics`,`audit`,`wrap`) (= `contracts/enums/outbox-item-kinds.json`; the kinds added later are listed in `03-api.md` §6.1 - among them ADR-631's `session_release`, runner migration `0072_session_release_item`, and `child_prompt`, `0073_child_prompt_item`), `body_ct` bytea (item body as plaintext JSON encrypted with the storage key), `sealed` jsonb NULL (for `event`: the sealed event, stored at the first push attempt and reused for every retry; replaced only after `status:"reseal"`), `created_at`, `pushed_at` NULL, `task_tag` bytea NULL (the SHA-256 of a prefix and the task of an `event` item, `taskseal.tag`; migration `0083_sealed_results`, also in `outbox_held`). An event of a task keeps its body and its sealed event sealed with the task's key as well, only its header in the clear (`agent_runner.taskseal`, ADR-776 §2a) | operation registrations, credentials and device responses use their own endpoints (`03-api.md` §6.1), never the outbox; after a store wipe numbering continues at `last_origin_seq + 1` from `GET /v1/device/state`; acknowledged items older than 1 h are deleted (a prefix only, the newest item stays; KOR-03, `05-runner.md` §2.3); events that cannot be sealed yet wait in `outbox_held` (ADR-047) |
| `sync_state` | `key` PK, `value` | `pushed_origin_seq`, `hub_ws_last_connect`, `outbox_numbering` (counted up by every renumbering that moved or took away a numbered item of the outbox, `sync.outbox.position`) |
| `inbox_cursor` | `scope_id` PK, `scope_seq` | |
| `golden` | `version` PK, `lima_name`, `claude_version`, `guest_version`, `image_digest`, `built_at`, `state` CHECK in (`building`,`ready`,`retired`), `guest_changes` text[] default empty (runner migration `0058_golden_guest_changes`) | `guest_changes`: the names of the guest contract changes of the golden's guest (`src/agent_guest/contract_changes/`), which the gates after guest 0.32.0 ask for (ADR-491); empty for a golden of the former rule |
| `vm` | `id` PK (`vm-<8 hex>`), `lima_name` UNIQUE, `golden_version`, `wg_id` NULL, `org_id` NULL, `state`, `control_token_hash`, `cpus`, `memory_mib`, `created_at`, `assigned_at`, `last_session_at` | several live VMs per workgroup and device (ADR-075 §4; the former partial UNIQUE index on `wg_id` is dropped by runner migration 0018); a VM belongs to one workgroup for its life |
| `session` | `id` PK, `task_id`, `org_id`, `wg_id`, `vm_id`, `parent_id`, `depth`, `uid` int, `state`, `claude_session_id`, `model_access`, `model_id`, `credential_owner`, `created_at`, `ready_at`, `ended_at`, `last_prompt_at` | |
| `prompt_delivery` | `event_id` PK, `session_id`, `state` CHECK in (`pending`,`registered`,`typed`,`accepted`,`refused`,`failed`,`withdrawn`), `via_agent` bool (the hub reported the author's agent, KOR-46), `updated_at` | `withdrawn`: final, never handed to a guest (ADR-083 §3) |
| `operation` | `id` PK, `session_id`, `task_id`, `wg_id`, `type`, `state`, `params` jsonb (plaintext, local only), `result` jsonb (only the reference keys of its type, `operations.records.REFERENCES`), `result_ct`/`answer_ct` bytea (the whole result and answer sealed with the task's key, migration `0083_sealed_results`, ADR-776 §2a), `error_code`, `dedupe_tag`, `attempt`, `created_at`, `updated_at` | |
| `guest_cursor` | `vm_id` PK, `journal_seq` | |
| `credential_cache` | (`owner_id`,`kind`) PK, `version`, `record` jsonb (encrypted record as stored at the hub) | decrypted only in memory; for `github` the owner's primary record. Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §6 (rule [E-62](../KONZEPT.md#e-62), step P6): this table and the other credential tables of the runner store (`github_identity_cache`, `github_minted`, `subscription_cache`, `subscription_renewal`, `operator_binding`, `operator_origin`, `operator_github_user`, `mailbox_seen`, `access_limit`, `dfx_key`, `dfx_key_issued`, `orchestrator_state`) and the `scope_key` rows of the scopes `cred` and `platform` are emptied on a runner device of the platform; their functions run in the central executor. The rows below describe the state built today |
| `subscription_cache` (KOR-69, runner migration 0032) | Claude subscription records by ID (encrypted as at the hub, with owner, primary mark and version) | the further subscriptions this device logs in, measures and re-seals (ADR-090) |
| `subscription_renewal` (KOR-71, runner migration 0033) | renewals of further subscriptions not yet confirmed by the hub: the sealed next record version and the sealed record it replaces (ciphertext only) | the device that measures an owner stores the provider's new tokens before it writes them (ADR-092 §2) |
| `github_identity_cache`, `github_selection`, `github_default` (KOR-47) | identity records by ID (encrypted as at the hub, with owner and version); the GitHub identity of each session and its task; the defaults of the organizations and workgroups the device is assigned to | the last answer of the hub is kept, so a restart without the hub never acts with another account (ADR-078 §3) |
| `github_enablement`, `github_enablement_known` (ADR-113, runner migration 0055) | the workgroups each company record is enabled for, from `github_enablement` of the desired state; one row in `github_enablement_known` once a hub sent the field | while no hub sent it every company record of the task's organization stays usable (ADR-078); the last answer is kept like the defaults |
| `skill_settings` (ADR-433, runner migration 0076_skill_settings) | (`org_id`, `target_id`) PK, `event_id`, `scope_seq`, `author_sig`, `sealed` | the newest verified `settings.skills` event per organization and target (the organization's source or a workgroup's override), kept as received and opened only into memory at a session start |
| `device_request` | `id` PK, `kind`, `user_id`, `state`, `updated_at` | local progress of multi-step requests |
| `telegram_poll` (ADR-706, runner migration `0077_telegram`) | `owner_id` PK, `session_id`, `session_created_at` (the newest local main session of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed), kept after it ended; remembered also while the owner has no cached `telegram_bot` record, so a session that ended before the record came is still served), `record_version`, `record_id` and `bot_id` of the `telegram_bot` record the row belongs to (another record ID - a disconnect and a new connection, also at version 1 - counts as a new record: state `unchecked`, nothing confirmed, not `served` until the hub takes a status), `confirmed_version` (the record version whose `getMe` named that bot; `ok` is reported only for it), `linked_version` and `linked_record` (the newest version and the ID of the record this device wrote with a linked account; no poll while the cached record is that record at an older version, cleared once it holds that version, is another record or none), `update_offset` (the confirmed `getUpdates` offset; 0 again when the record names another bot, the lowest ID returned when Telegram numbered the updates afresh after a week without one), `state` CHECK in (`unchecked`,`ok`,`token_revoked`,`conflict`,`unreachable`,`mismatch`), the counters `refused` and `blocked` (0 again for another bot, stopped at `COUNTER_MAX`), `reported_state`, `reported_refused`, `reported_blocked` (what the hub was told last), `retired` (the hub refused this device's status: it means another session; `session_id` is then the next local candidate it is asked for, `session_created_at` stays the newest seen), `served` (the hub took a status with `session_id`; the mirror sends only then; cleared by any refusal but a `5xx` or `429`, by the daemon's first alignment and when the owner's tasks stop), `updated_at` | the Telegram bridge of the hosted orchestrator (`05-runner.md` §17.8); like the three tables below IDs, offsets, states and counters only, never a token, an account record (the linked accounts stay in the sealed `telegram_bot` record; a row names a Telegram user or chat by its ID only), a code or a text. These four tables are on a runner device only because of the deviation from E-62 / ADR-538 named in ADR-706 ("Deviation from E-62 / ADR-538 (open owner decision)"; KONZEPT part D, row E-62 Telegram-Brücke), which ADR-835 widens by the voice messages the device downloads with the token (`getFile` and the download) and carries in memory, for the one hand-over only, to the orchestrator's guest, which transcribes them offline - these tables hold no audio and no transcript either |
| `telegram_update` (runner migration `0077_telegram`) | (`owner_id`,`update_id`) PK, `state` CHECK in (`held`,`delivering`,`accepted`,`uncertain`,`refused`,`answered`), `attempts`, `event_id` NULL (the event ID of its prompt, stored with the first hand-over and used by every later one), `unknown` (once any hand-over had an outcome nobody can tell; it never goes back), `owed` NULL CHECK in (`notice`,`link_failed`) (the text a `/start` kept for the bot's pause is owed, decided when it was kept; it never changes), `updated_at` | one row per update not yet confirmed at Telegram, deleted once a `getUpdates` confirmed an offset beyond it, the record names another bot (Telegram numbers updates per bot) or Telegram numbered the updates afresh; `held` waits for the orchestrator or, for a fixed text, for the end of the bot's pause, `delivering` is being handed to the guest (found after a restart it is handed over again with the same event ID, so the hub refuses a repeat and no second prompt arrives); an `unknown` update ends `uncertain` with "may not have arrived", never "not running" or "not delivered" (`05-runner.md` §17.8 item 3) |
| `telegram_out` (runner migration `0077_telegram`) | (`session_id`,`message_id`,`chat_id`) PK, `state` CHECK in (`pending`,`sent`,`blocked`,`failed`), `parts_sent`, `attempts`, `next_at` NULL, `updated_at` | the mirror: one row per assistant message and linked chat; `parts_sent` is stored after each part, so each part goes at least once (a crash between Telegram's answer and storing it sends that part again; `05-runner.md` §17.8 item 4); rows older than 7 days are deleted |
| `telegram_notice` (runner migration `0077_telegram`) | (`owner_id`,`user_id`) PK, `sent_at` | the end-to-end notice was sent once into the chat of that linked Telegram account (once per account, not per link) |
| `browser_session` (KOR-44, migration 0028) | `browser_id` PK (`br-<12 hex>`), `operation_id` NULL (implicit open), `session_id`, `task_id`, `org_id`, `wg_id`, `workvm_id` NULL, `state` CHECK in (`open`,`closed`), `seq`, `frame_seq`, `idle_seconds`, `url`, `ready_ms`, `implicit`, `opened_at`, `last_call_at`, `closed_at`, `close_reason` | one open row per session (unique partial index); a row stays open across a lost VM or a restart (13-work-vm.md §13.2); `runner.workvm` scope `browser` holds its VM |

`runner.workvm` also has the scope `login` (KOR-73, migration 0039, ADR-100 §3): the browser sandbox of one Claude login, `session_id` = the login request, task, organization and workgroup the nil UUID, teardown reason `login_ended`; it counts for no limit and is not billed.
| `ping` | `id` uuid PK, `session_id`, `kind` CHECK in (`whiteboard.entry`,`subagent.finished`,`operation.finished`), `level` NULL CHECK in (`org`,`workgroup`,`task`) (set exactly for `whiteboard.entry`), `ref`, `created_at`, `sent_at` NULL, `delivered_at` NULL, `wake` boolean NOT NULL DEFAULT true (`20261210102738_wait_wake`) | pings this device hands to a guest: the durable `pings` of `GET /v1/device/state` and the runner's own `subagent.finished`/`operation.finished` (05 §9); `sent_at` once the guest kept it (unsent rows are resent by reconcile), `delivered_at` once the guest journaled `ping.delivered`; `wake` false for the end of a child whose VM moved - only a ping with `wake` true may wake an idle main session (05 §9 "Wake"); rows of sessions ended an hour ago are deleted (RUN-14) |

Further runner tables added by later migrations (`profile_event`, `prompt_event`, `workgroup_settings`,
`operation_result`, `metric_pending`, `read_event`, `operator_binding` – the operator's token file a session is bound
to, file name only, ADR-052; KOR-50 / ADR-081: `access_limit` – used-up or blocked subscription accesses kept across
restarts, `model_pause` – sessions paused for model quota; FIX-02 (migration 0041): `turn_retry` – turns a model rate
limit ended and their continuation, and the cause `retry` of `platform_prompt`; `dfx_key` – the sealed envelope of an org device's DFX key
per organization, `dfx_key_issued` – the requests an issuing platform device answered; KOR-35: `usage_pending` – the
usage deltas of a session merged over 10 s before they become one outbox item `usage`, counts only, ADR-086; KOR-45:
`subagent_instruction` – the instructions of a child session in their order of creation with their acting user and
when each was handed over, accepted and its turn ended, no text, ADR-088 §1; ADR-631 §7 (migration
`0079_remote_children`, `agent_runner.subagents.remote`): `remote_child` – on the parent's device a child the hub
placed on another device, with its session, parent, task, organization and workgroup IDs, the parent's
`subagent.request`, when the device learned of it, the state the hub lists for it and when it ended, one small row per
child kept like `session`, `remote_child_event` – the verified `session.output` events and the marks (`session.status`) with which the child's
device names the instruction a turn began and ended with (`turn_end` for the end mark) of such a child, kept sealed
as received and dropped an hour after the child ended, `child_params` – on the child's device the verified
`operation.params` events of `subagent.request`/`subagent.instruct` of other devices, kept sealed as received, each
dropped a day after it arrived, never while the hub lists its instruction, and `subagent_instruction.requested_model` – on the child's
device the `model_id` of such a child's `subagent.request`, kept with its first instruction (no operation row of the
request is there), so a resumed child keeps its requested model and its model family's week counts (HOT-31);
HOT-28 (migration 0040): `platform_prompt` – the continuation prompts the runner wrote itself for an interrupted turn with the acting user of that turn, the
cause (`credit`, `model`; later `retry`, `branch`, `mode` and `wait`, the wake of an idle main session for a subagent
or an operation it waits for, migration `20261210102738_wait_wake`) and when the guest accepted it, no text, and
`actor_id` on `credit_pause` and `model_pause`
– the acting user of the turn a pause interrupted; KOR-70: `golden_switch` – a workgroup VM
replaced by one of a newer golden while sessions on it were paused, `golden_switch_hold` – since when a cause holds
an outdated VM, and the column `context_session.checkpoint_state` – what the newest checkpoint request ended with,
ADR-093; HOT-24: `golden_switch_attempt` – the switch's starts for fresh checkpoints and failed attempts,
`golden_switch_request` – the switch requests it took over, both kept across restarts, and the columns
`context_session.impossible_reason`/`impossible_turns` – a session that can never be checkpointed on its VM, ADR-093
addendum HOT-24; HOT-38: the column `vm.dedicated_task_id` – the task a VM of a test workgroup was made for
(migration 0044, ADR-112, `05-runner.md` §3.10) and `vm_replace_request` – the VMs an operator asked to replace with
`agent-runner vm replace`, `(vm_id, requested_at)`, removed once the VM is gone (migration 0045, §3.5), and
`vm_cordon` – the workgroup VMs an operator closed for new sessions with `agent-runner vm cordon`, `(vm_id,
cordoned_at)`, removed by `vm uncordon` or once the VM is deleted or replaced (migration `0060_vm_cordon`, ADR-075
addendum 10, `05-runner.md` §3.3); ADR-110 §6
(migration 0046): the column `operation.dfx_admitted_at` – when the runner's pre-check admitted a `dfx.debug` query, the
only queries the bounds count; HOT-43 (migration 0048, ADR-352 §3): `branch_keeper` – one row per session, pull
request and base tip the branch keeper acted on (`outcome` `merged`, `stale`, `conflict`, `behind`, and since migration
0057 `merging` while it moves the branch, since migration `0061_keeper_findings` `findings` for a finding of the branch's
migrations the keeper renames nothing for; since ADR-497 a clean base without a finding of the branch's migration
numbers gets no row), the merge commit, the conflicting paths (since ADR-681 a `behind` row of a merge a company
account's GitHub App may not write for lack of `workflows` names the path `.github/workflows/`), when the notice was handed over and, since migration
`0061_keeper_findings`, the migration note of a `findings` row whose notice reached the session (`findings`); since
ADR-608 the central conflict watch (`github.watch`) writes `conflict` rows too, also for pull requests the device did
not open (the links the hub assigns, and those the task continues with `github.merge_base`), and renews a `conflict`
row of the same tip - or a told row of another outcome, or an untold one for a session the keeper does not tell,
`findings` kept - when a new head conflicts with other files (new head, paths and `created_at`, `merge_sha` and
`notified_at` cleared), and clears `notified_at` of a conflict row whose notice the session's agent will not take any
more (the session ended, or the notice was withdrawn); and the cause
`branch` of `platform_prompt` (also the answer of `github.moved_target`, ADR-497); ADR-497 (migration
`0059_moved_target`): `moved_target` - per main session the last turn end checked for a moved target branch as its
reason (the ID of its last assistant message), whether that check is final, the answers in a row, the pull requests
named in the answer and, since migration `0062_moved_target_turn_start`, the start of the turn the check read and
whether a second check confirmed it (`confirmed`); review
of HOT-43 (migration 0057): the column `workspace_state.artefacts` –
the build artefacts the remembered tree tracks; ADR-776 (migration `0081_task_wipe`): `task_wipe` – one row per task
the desired state named closed whose traces the device has not wiped yet (`task_id` PK, `closed_at`, `state`
`waiting`/`failed`, `reason` a closed code, `attempts`, `next_at`, `learned` `closed`/`gone`), deleted in the transaction that deletes every row
of the schema owned by the task's IDs (`05-runner.md` §6.8), `github_archive_use` (`name` of a kept GitHub archive,
`task_id`, PK both) and `context_blob_use` (`sha` of a blob of the encrypted blob store, `task_id`, PK both) – the tasks
that used each archive and blob; the wipe of a task removes those no other task used and deletes the task's rows;
ADR-776 (migration `0082_read_refetch`): `read_refetch` –
one row per workgroup scope a wiped task had kept read or profile events in (`scope_id`, `task_tag` = SHA-256 of a
fixed prefix and the task ID, never the ID, PK both; `from_seq`, `upto_seq`; `title_seq`, `agent_name_seq` the scope
positions of the task's kept `task.meta` and `task.agent_name`, NULL none kept, 0 kept without a position): a later
read of the task asks the hub for that range again - the title (also of a session start's harness context) and agent
name by their position, one request each, and only while the device keeps no such event of the task since -,
only into memory (`agent_runner.queries.refetch`); `read_refetch_withdrawn` – `event_tag` PK, the
SHA-256 of a fixed prefix and the event ID of a prompt of a wiped task this device withdrew, so the refetched chat
leaves it out); ADR-776 (migration `0084_merge_gate_facts`): `merge_gate_fact` – what the merge gate of a workgroup
reads of a wiped task (`seq` PK, `wg_id`, `kind` `verdict`/`commit`, `session_tag` = SHA-256 of a fixed prefix and the
session ID, never the ID; of a verdict `repo`, `number`, `head_sha`, `outcome`, `profile`; of a commit `sha`;
`created_at`), written by the wipe before it deletes the task's rows and read by `agent_runner.reviews.store` next to
the live `runner.operation` rows) and added columns are listed in
[`../spec-deviations.md`](../spec-deviations.md#02-data-model).

## 5. Guest journal (SQLite, `/var/lib/agent-guest/journal.db`, owner root (the `agent-guest-control` process), 0600; the unprivileged `agent-guest-api` process writes only through `api.sock`)

| Table | Columns | Notes |
|---|---|---|
| `journal` | `seq` INTEGER PK AUTOINCREMENT, `ts` text, `session_id`, `kind`, `body` text (JSON; sealed for a session with a journal key) | append-only by code; rows acked by the runner (`POST /v1/journal/ack`) and older than 24 h are pruned (at start and every 10 min). For a session that got a folder key (`fs_key`) the `body` of a kind with content (all but `session.state`, `guest.error`, `usage`, `session.tools_ready`, `session.pr_missing`, `ping.delivered`, `metrics`) is `{"sealed": …}` under the session's journal key, `pending.request`, `pending.answer` and `prompt_registry.speaker` are sealed the same way and `prompt_registry.sha256` is keyed with it (`agent_guest.journalseal`, ADR-776 §4): the key lies in the session's encrypted folder (`journal.key`) and comes from the task's key, so the wipe leaves only ciphertext of them |
| `session` | `id` PK, `uid`, `token_sha256`, `state`, `workspace`, `claude_session_id`, `created_at` | token compared constant-time against the hash |
| `prompt_registry` | (`session_id`,`sha256`) PK, `registered_at`, `used_at` NULL, `speaker` NULL | `speaker`: the sender line the runner registered with the prompt, returned by `prompt.check` with the acceptance (ADR-083 §1) |
| `pending` | `id` PK, `session_id`, `kind` CHECK in (`operation`,`query`), `request` text, `state`, `answer` text NULL, `created_at` | MCP calls waiting for the runner; a row unanswered for 1 h is removed (at start and every 10 min) with `guest.error pending_expired` of its session (KOR-02) |
| `ping` | `id` PK, `session_id`, `kind` CHECK in (`whiteboard.entry`,`subagent.finished`,`operation.finished`), `level` NULL, `ref`, `created_at`, `noticed_at` NULL, `delivered_at` NULL | content-free notices; `noticed_at` when a hook answer carried the notice, `delivered_at` when `get_notifications` returned it (RUN-14) |

Journal kinds: `session.state`, `session.output`, `session.tool`, `session.hook`, `session.file`,
`session.terminal`, `session.tools_ready`, `session.pr_missing`, `usage`, `operation.request`, `platform.query`, `ping.delivered`, `platform.read`, `platform.refused`, `metrics`, `guest.error`.
Bodies are defined in `03-api.md` §7.2. The draft pull request watch (`agent_guest.draftpr`, contracts/changes/DRAFT-PR.md)
keeps its per-task state in `guest_meta` under the key `draft_pr:<task_id>` (`{repos: [<owner/name> a main session was
told of], prs: [<owner/name> with a known pull request], journaled: [<owner/name> with a session.pr_missing record],
notices: {<session>: text}}`), not in a table of its own.

## 6. Migrations

| Item | Hub | Runner | Guest |
|---|---|---|---|
| Location | `src/agent_hub/db/migrations/<version>_<name>.sql`: `NNNN` numbered until the switch of ADR-504, then a 14-digit ID (`scripts/new_migration.py`); rules in `agent_hub.db.migration_files` | `src/agent_runner/store/migrations/<version>_<name>.sql` (same rules, `agent_runner.store.migration_files`, a byte copy) | `src/agent_guest/schema.sql` (+ `PRAGMA user_version`) |
| Tool | `agent-hub migrate` (owner DSN; refuses superuser and the writer role; `SET ROLE NONE`, `search_path = pg_catalog, pg_temp`; advisory lock `742180100`, 60 s lock timeout) | applied by `agent-runner` at start under advisory lock `742180200` | applied by `agent-guest` at start |
| Version table | `hub.schema_version(version bigint PK, name, checksum text, applied_at)`; `agent-hub migrate` widens an `integer` column itself (ADR-504 §3) | `runner.schema_version` (same; created as `bigint`, an older `integer` column widened) | `user_version` |
| Rules | forward-only; the applied versions are a set: every applied row needs a file with the same version, name and checksum (`migration_checksum_mismatch`), pending migrations run in version order, a pending number must be newer than every applied version, a pending ID may be older (a late migration); `-- requires: <stem>` headers name an older migration of the same series; a migration never edits an applied file; every migration has a test that applies it on the previous schema with fixtures | same, with version and checksum compared and `migration_unknown` for an applied version without a file | the golden image version pins the schema; a new schema needs a new golden image |
| Output | one line: `applied <n>`, `unchanged <n>` or `failed <step>`; never database error text (legacy rule). `agent-hub migrate --plan` applies nothing (read-only transaction, no lock, no widening): `plan <applied> <pending>`, and with `--list` each pending version on its own line, a late one followed by ` late` (ADR-504 §9) | same (no plan) | log line |

Each series directory also keeps `released.txt` (ADR-504 §4 and §7): a first line `# seed <release>`, then
`<stem> <release>` per migration a release shipped; the release script appends the stems of each release in a pull
request to develop before the cut. The loaders read only `*.sql`. A listed migration is never renamed; the repair of a
duplicate on develop (ADR-504 §7) moves only unlisted ones. `tests/platform/migrations/test_order.py` replays the
release histories of both series from `released.txt` and compares each with a fresh database (ADR-504 §4). Column
positions can differ between such databases, so no code depends on them: no `INSERT` or `COPY` without a column list,
no `TABLE <name>`, no `RETURNING *` and no star in a list of columns outside a subquery
(`tests/platform/migrations/test_positions.py`, whose docstring lists the forms), and the restore matches rows by column
name (DR-01).

Test databases: `AGENT_HUB_TEST_POSTGRES` (fixture creates `t_hub_<hex>` with owner/writer roles, pattern of
`agent-core/tests/conftest.py`), runner tests use `AGENT_RUNNER_TEST_PG` or an ephemeral cluster (pattern of
`agent/tests/conftest.py`).
