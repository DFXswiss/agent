# 02 Data model: hub, runner store, guest journal, event log, migrations

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#02-data-model) (DOC-01).

Status: binding.
Column types are PostgreSQL unless stated.
All timestamps `timestamptz` (UTC).
All IDs
`uuid` (UUIDv7) unless stated.
`bytea` holds raw bytes (APIs carry them as b64u).
Names in this document are
the names in code; renaming requires an ADR.

## 1. Principles

1. The hub stores **ciphertext + the metadata of `04-crypto.md` §7** – nothing else.
   A column that would hold
   confidential plaintext is a defect.
2. **Append-only** tables carry the trigger `hub.refuse_change()` (pattern of `agent_core/record/migrate.py`):
   `BEFORE UPDATE OR DELETE … FOR EACH ROW` and `BEFORE TRUNCATE … FOR EACH STATEMENT`, `ENABLE ALWAYS`.
   Marked **[AO]** below.
   **One exception** (HOT-37, [ADR-111](../adr/111-bounded-hub-storage.md) §2, hub migration
   0051): a `hub.event` row of kind `session.terminal` may be deleted, only through the owner's function
   `hub.prune_terminal` (`SECURITY DEFINER`, which alone sets the transaction-local switch the trigger lets through),
   and the delete is accounted for in `event_pruned` in the same statement.
   Prepared the same way, run only by
   `storage-cleanup --apply --class browser-pictures` (the owner's apply; without `--apply` the command only counts): a row of kind `browser.action` through `hub.prune_browser`.
   Decided by the owner on 2026-12-15 ([ADR-111](../adr/111-bounded-hub-storage.md) addendum 2026-12-15 on event contents, migration `20261215135002_event_contents_cleanup`), run only by `storage-cleanup --apply --class event-contents-2026-12`:
   a row of kind `session.tool`, `operation.result`, `workvm.run` or `session.file` stored before 2026-12-14 with more than 8192 sealed bytes, through `hub.prune_event_contents`, which writes its placeholder into `event_removed` in the same statement.
   With the owner's decisions there are three such exceptions for `hub.event` (terminal, browser pictures, event contents), each only through its own owner's function and each accounted for in `event_pruned`.
   A fourth is a retention ([ADR-3022](../adr/3022-what-the-hub-stops-keeping.md), migration `20261226200100_bounded_retention`): `session.hook` and `platform.read` go 14 days after the hub stored them through `hub.prune_expired_events`, once the audit counted them, accounted for in `event_pruned` as well.
   The archive `context_chunk_removed` has one too: a chunk goes 72 hours after its removal through `hub.prune_context_archive`.
   The row trigger of `audit` runs its own guard `hub.refuse_audit_change()` (ADR-063 §6, migration `20261215135608_audit_anchor`): the legacy read rows of §2.9 may go until the audit has its anchor.
   Every other UPDATE, DELETE or TRUNCATE of an [AO] row is
   refused.
3. **Projections** (derived from the membership log, platform log and events) are updated in the same
   transaction as the appended source row and can be rebuilt with `agent-hub rebuild-projections`
   (test: rebuild equals incremental state).
   Marked **[P]**.
4. Roles: owner (migrations only, `AGENT_HUB_OWNER_DATABASE`), writer (the hub, `AGENT_HUB_DATABASE`).
   PUBLIC is revoked.
   Writer gets `SELECT, INSERT` on [AO] tables and `SELECT, INSERT, UPDATE, DELETE` on the
   others.
5. Lists exposed to the UI are **newest first** with a deterministic tie-breaker (`created_at DESC, id DESC`),
   per the repository rule; documented exceptions: chat/event streams and logs (ascending by sequence).
6. **The hub does not delete of its own accord** ([E-66](../KONZEPT.md#e-66), [ADR-111](../adr/111-bounded-hub-storage.md) §7).
   People may delete, and E-66 does not ask for a copy of what a person deletes.
   The built hub still keeps one in the places below ([KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen)).
   Where a
   note below says that the hub deletes, purges, prunes, removes, expires, overwrites, replaces or resets a row or a
   column, the live table changes as described, but the old row is kept (§2.10): in `hub.row_history` by the trigger
   `hub.keep_row()`, or, for the bulk tables, in the archive `hub.<table>_removed` the retention job moves it into.
   Exempt are only the tables and columns §2.10 names, each with its reason.
   No API reads the kept rows.

## 2. Hub schema `hub`

The community tables (`community_*`, migration 0014) are specified in `14-community.md` §2 (KOR-26, ADR-069).

### 2.1 Principals, authentication

- Table: `principal`
  - Columns: `id` PK, `kind` text CHECK in (`user`,`device`), `created_at`, `disabled_at` NULL
- Table: `user_identity`
  - Columns: `user_id` PK→principal, `kem_pub` bytea(32), `sig_pub` bytea(32), `recovery_id` text UNIQUE, `created_at`, `id_sig` bytea(64) NULL, `id_invite_seq` NULL (both or neither)
  - Notes: identity public keys; `id_sig` = the identity proof of a registration through the platform invitation at `id_invite_seq` (ADR-060)
- Table: `user_settings`
  - Columns: `user_id` PK, `model_access` text CHECK in (`auto`,`subscription`,`api_key`,`platform`) default `auto`, `model_id` text NULL, `locale` text CHECK in (`de`,`en`) default `en`, `fallback_own_to_dfx` bool default false, `fallback_operator_to_platform` bool default true (KOR-50, [ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §1),
    `theme` text NOT NULL CHECK in (`system`,`light`,`dark`) default `system` (WM-04, hub migration `20261211172650_user_theme`, [ADR-906](../adr/906-work-management.md) §10: the theme of the web client, `system` follows the device;
    the column and its check exist in every environment, the field of `PUT /v1/me/settings` only while the feature `work_management` is on), `work_notifications` jsonb NOT NULL default `{}` CHECK a JSON object (ADR-906 §9, hub migration `20261211180947_work_watchers`: the person's preference per notification kind of work management, an object from the preference key of a kind to a boolean;
    an absent key counts as true, so existing rows notify until the person says otherwise),
    `subagent_model_id` text NULL (the model of the person's subagents - the child sessions of `subagent.request` of the person's tasks that name no model themselves; NULL: like the main agent;
    [ADR-1032](../adr/1032-a-personal-model-for-subagents.md), hub migration `20261212110636_subagent_model`), `updated_at`
  - Notes: plaintext preferences
- Table: `identity_bundle`
  - Columns: (`user_id`,`slot`) PK, `ct` bytea, `updated_at`
  - Notes: slots `passkey:<b64u id>`, `recovery`; with [ADR-563](../adr/563-one-account-model.md) (AUTH-03) also `password`, `passphrase:<b64u id>` and `key:<key_id>` (`04-crypto.md` §4.1), each written with `method_sig`
- Table: `hosted_orchestrator`
  - Columns: `user_id` PK, `task_id` UNIQUE FK task (cascade), `created_at`
  - Notes: the user's hosted orchestrator, kept for the hub code of the previous release (ADR-320, ADR-432 §7, ADR-763; migration `0053_hosted_orchestrator`)
- Table: `hosted_orchestrator_task`
  - Columns: `task_id` PK FK task (cascade), `user_id` (unique, migration `0097_hosted_orchestrator_one_per_user`; index with `created_at`), `created_at`, `number` (≥ 1; 1 since ADR-763)
  - Notes: one row per hosted orchestrator of a user (ADR-432 §7; migration `0088_hosted_orchestrator_tasks`), at most one per user (ADR-763 §2): the hub refuses a second one under the user's lock, and the unique index refuses it in the database (`409 orchestrator_unavailable`, `exists`); the hub reads it together with `hosted_orchestrator`
- Table: `passkey`
  - Columns: `credential_id` bytea PK, `user_id`, `public_key` bytea(65) (uncompressed P-256 point; only ES256 is offered and accepted), `sign_count` bigint, `transports` text[], `prf_seen` bool, `created_at`, `last_used_at`, `removed_at` NULL
  - Index: `passkey_user_used` (`user_id`, `last_used_at DESC`, `credential_id`) of the ones not removed, the order in which `GET /v1/me/approval-passkeys` answers them page by page (migration `20261227063743_passkey_user_used`)
  - Notes: verification via `agent_core.passkey`; since 2026-12-26 one that is not removed is also an approval key of its person (ADR-849 section 5), read from here and never copied; an approval changes neither `sign_count` nor `last_used_at`
- Table: `approval_passkey`
  - Columns: `credential_id` bytea PK, `user_id` (index with `created_at`), `public_key` bytea(65) (uncompressed P-256 point, ES256 only), `sign_count` bigint, `created_at`, `retired_at` NULL
  - Notes: the dedicated approval passkeys of deploy approvals, possible and never needed (ADR-849 section 5, migration `20261216011500_approval_passkey`), apart from `passkey`, so the sign-in never knows them; several per user, retired and never deleted (only the release of an unaccepted registration deletes them, kept by the history trigger), no name (the authenticator keeps it)
- Table: `ceremony`
  - Columns: `id` PK, `kind` CHECK in (`register`,`login`,`add_passkey`,`recovery`,`recovery_rotate`,`add_approval_passkey`), `challenge` bytea(32), `user_id` NULL, `invite_id` NULL, `hub_value` bytea NULL, `created_at`, `expires_at` (= +300 s), `used_at` NULL, `pairing_id` NULL (a login that confirms an agent pairing, KOR-24)
  - Notes: leaves the table after 1 day (job `auth.ceremony_purge`); the row is kept in `row_history` without `challenge` and `hub_value` (§2.10); exported for the org's users with `challenge` replaced by 32 zero bytes, `hub_value` replaced by 32 zero bytes where it was set (NULL stays NULL) and `expires_at` = `GREATEST(LEAST(expires_at, export time), created_at + 1 µs)`, `used_at` untouched;
    both consume paths refuse `expires_at <= now` (`auth/ceremonies.py:160`, `auth/recovery.py:220`), so a restored ceremony never completes (a ceremony without a user goes by its pairing's user or session, else with the org of its invitation, a platform invitation's hub-wide, otherwise into no export);
    `recovery_rotate`: passkey proof before a recovery code is replaced, a further sign-in passkey is added (`03-api.md` §4.1, KOR-01, `04-crypto.md` §5.6) or an approval passkey is registered (`03-api.md` §4.1b, ADR-849 section 5)
- Table: `browser_session`
  - Columns: `key_id` text PK (`session.<32 hex>`), `user_id`, `credential_id`, `public_key` bytea (P-256 point), `statement` text, `created_at`, `expires_at`, `ended_at` NULL, `pairing_id` NULL (KOR-24)
  - Notes: with [ADR-563](../adr/563-one-account-model.md) (AUTH-03) the session names its sign-in method (`method_id`, a new table of the methods) instead of requiring `credential_id`; the recovery session has none (`04-crypto.md` §5.14.6)
- Table: `agent`
  - Columns: delegated agent access of a user (`11-agent-access.md` §2, migration 0010): `id` PK, `user_id` NULL, `kem_pub`, `sig_pub`, `state`, `bundle_ct`, `label_ct`, `claim_hash`, `claim_misses`, `source`, `created_at`, `expires_at`, `confirmed_at`, `claimed_at`, `last_used_at`, `revoked_at`;
    hub migration 0026 (ADR-082): `own_identity` bool, `held_identity` bool (default true), `gen` int NULL, `cert` bytea(64) NULL, `user_ct` bytea NULL (sealed user anchor, in `bundle_ct`'s place), `session_id` uuid NULL, `revoked_reason` NULL CHECK in (`revoked`,`replaced`,`unclaimed`,`session_ended`);
    KOR-57 stage b (migration 0031, ADR-082 §6): `device_id` uuid NULL and `device_sig` bytea(64) NULL (exactly with `session_id`: the orchestrator session's device and its signature over the keys' fingerprint), `handover_sig` bytea(64) NULL (the task owner's signature over `handover_ct` of a session row);
    migration `20261212103500_orchestrator_vm_claim` (ADR-320 §4): `vm_claim` NULL CHECK in (`claimed`,`missing`,`lost`), `vm_claim_at` timestamptz NULL (exactly with `vm_claim`), `vm_claim_outcome` text NULL (an error code), `vm_claim_missing_since` timestamptz NULL (the hub's time of the first `missing` report without a `claimed` one between,
    restarted when the session comes back into `working` or `idle` from a pause; set whenever `vm_claim` is `missing`, kept when it becomes `lost`, cleared by `claimed`): the claim in the session's VM as its device last reported it (outbox item `orchestrator_claim`);
    a claim still `missing` 1800 s after `vm_claim_missing_since` while its session is `working` or `idle` becomes `lost` and revokes the agent (`orchestrator.RESTORE_BOUND_SECONDS`); a paused session's agent is never revoked by the bound
  - Notes: a confirmed or active row holds `bundle_ct` or `user_ct`; an own-identity row has `cert` and `gen` and no `bundle_ct`; `gen` counts per user (`max+1`), so an own-identity row is revoked (`unclaimed`), never deleted
  - Partial index `agent_revoked_device` (`device_id`, `revoked_at`) WHERE `state` = 'revoked' AND `session_id` IS NOT NULL: the withdrawn session orchestrators of a device, by their revocation.
    It serves `orchestrators` of the device state (`agent_hub.agents.orchestrator.pending`), which names the newest of them so the device deletes the state it keeps of them (ADR-940 §7); built concurrently, hub migration `20261224160720_agent_revoked_device`.
  - Partial index `agent_user_live` (`user_id`, `created_at` DESC, `id` DESC) WHERE `state` in (`confirmed`,`active`): the live agents of a user, for the page and the total of `GET /v1/me/agents?state=live`; built concurrently, hub migration `20261226103100_agent_user_live`.
- Table: `request_nonce`
  - Columns: (`key_id`,`nonce`) PK, `seen_at`
  - Notes: rows older than 600 s leave the table by the job `request_nonce.purge` (a reuse past the window replaces its row); from E-66 until decision B they moved to `request_nonce_removed` (§2.10); the replay check reads only this live table; columns `owner_kind` text NULL CHECK in (`device`,`user`,`session`,`hub`,`none`) and `owner_id` uuid NULL (`20261210092541_removed_archives`, backfilled;
    BEFORE INSERT trigger `request_nonce_owner` with `hub.nonce_owner(text)` fills them when none is given); exported by the owner of its key (`NONCE_ROWS`): a `device.` key with its device's org, an `agent.` or `session.` key with the orgs of its user (from the live tables or their kept delete rows;
    an `agent.` key without a user with its session's org), `platform-root` hub-wide, a key without any owner or of no known form (`none`) in no export.
    Since decision B of 2026-12-14 (`20261214164822_narrow_archives`) they are deleted without a copy.
- Table: `device`
  - Columns: `id` PK→principal, `kind` CHECK in (`platform`,`org`), `kem_pub`, `sig_pub`, `owner_org` NULL, `state` CHECK in (`pending_certification`,`active`,`decertified`,`removed`), `enrolled_at`, `certified_seq` NULL, `agent_version`, `os`, `arch`,
    `capacity` jsonb (`{"vm_memory_budget_mib","vm_memory_used_mib","pool_ready"}` plus the optional counters of ADR-075 §2; no number of VMs a device could hold, `contracts/changes/VM-SLOTS.md`), `updated_at`, `offline_since` NULL (KOR-58), `features` text[] (capabilities announced on the last live-channel connection, e.g. `log.admit`;
    ADR-060), `name_hint` text NULL (the hardware name the runner proposed with its newest live-channel connection, header `Agent-Device-Name`, e.g. "Mac Studio M5 Ultra";
    migration 0049), `placement_paused_at` timestamptz NULL, `placement_paused_by` uuid NULL, `placement_pause_reason` text NULL (a platform operator closed the device for new sessions: since when, which user with the platform role `operator`, and the operator's reason of 1-200 characters; all three set together or all three NULL;
    migration `0091_device_placement_pause`, ADR-075 addendum 11),
    `placement_paused_release` text NULL CHECK 64 lower-case hex (the ID of the release request the platform closed the device for; a closed device names either this request or `placement_paused_by`, never both; migration `20261224111851_device_release_pause`, ADR-075 addendum 12),
    `runner_commit` text NULL CHECK 40 lower-case hex (the release commit its runner named on its newest live-channel connection, header `Agent-Runner-Commit`; NULL for a runner that named none; same migration; the history triggers `device_history` and `device_history_platform` keep the overwritten values of both columns, §2.10),
    `host_name` text NULL CHECK 1-100 characters without white space, control character or dot, never `localhost`, and only for `kind` `platform` (the first label of the host name the runner of a platform device named on its newest live-channel connection, header `Agent-Host-Name`; NULL while none is known and always for an org device;
    a display name only, operational metadata, `04-crypto.md` §7; migration `20261226212419_device_host_name`, ADR-3033; the history triggers keep its overwritten values),
    `load_score` smallint NULL CHECK 0-100 and `load_measured_at` timestamptz NULL (the device's current load score and the hub's time of its measurement: a copy of the newest row of `device_load`, written with it in the heartbeat's transaction and never moved back to an older time;
    both NULL for a device that never reported a measurement, both set otherwise; migration `20261210092700_device_load`, ADR-819 §3),
    `free_milli` smallint NULL CHECK 0-1000 and `free_binding` text NULL (`cpu`, `memory`, `disk`; both NULL or both set) (the free figure of that same newest row, written with the two columns before; NULL without disk figures or container size, and for a late measurement beside other disk figures, §2.8; migration `20261222145000_device_free_figure`, ADR-2020 D-2020-15),
    `retired_at` timestamptz NULL, `retired_by` uuid NULL, `retire_reason` text NULL (1-200 characters) (a platform operator retired the device for good: when, which user with the platform role `operator`, why;
    all three set together and only with `state = removed`, or all three NULL; the trigger `device_retired_final` refuses every change of a retired row's three columns and of its state, and the projections of `device_certify` and `device_decertify` leave a retired device alone; migration `20261212091414_device_retirement` of the hub series, ADR-1006),
    `vm_class` text NULL (the stored class of the device, a class name of `contracts/vm/packages.json` checked by its form: derived once from the chip of its first hardware name, set by a platform operator, NULL for a device without a class; migrations `20261214092727_device_vm_class` and `20261214163000_device_class_from_chip`, ADR-1085 D15),
    `runner_version` integer NULL CHECK ≥ 1 (the runner version its runner named on its newest live-channel connection, header `Agent-Runner-Version`; NULL for a runner that named none, which counts as below every minimum; migration `20261215141500_device_runner_version`, KONZEPT E-89, ADR-1299),
    `runner_below_since` timestamptz NULL (the first connection the hub judged its runner below the minimum, kept across reconnects while it stays below, NULL once it meets the minimum; the failover sweep moves its resting sessions only `agent_hub.failover.outdated.GRACE` after it; migration `20261221172355_device_runner_below_since`, ADR-1299 amendment of 2026-12-21)
  - Notes: a retired device keeps its row (E-66): it is refused (`401 key_revoked`, the rule of `removed`), in no device list (`GET /v1/orgs/{org}/devices` keeps its row with `retired` while it is an active org member, for the clients' filter), failed at once for the device-failure sweep, and its ID never enrolls again (`409 id_conflict`).
    The scheduler reads the pause on every placement and counts a closed device as offline, and places a new session on the eligible device with the lowest `load_score` that is fresh - measured at most 30 s before the hub's clock (03-api.md §4.6.2).
    The load measurement of a heartbeat (`cpu_use_pct`, `memory_use_pct`) is never part of the stored `capacity`: `device_load` and the two columns hold it.
    A stored `capacity` of a heartbeat before ADR-819 may still hold `cpu_load_pct` and `cpu_load_max_pct`: the hub reads neither (`Capacity.of` takes only the counters it knows), they give no score, and the device's next heartbeat replaces the object
- Table: `device_presence`
  - Columns: `device_id` PK, `hub_instance` text, `connected_at`, `last_heartbeat_at`, `inbox_drained` uuid[] NULL (the scopes the device's last pull with cursors and without `kinds` drained; NULL after a connect until the next pull; migration 0063_device_pull_epochs), `disconnected_at` timestamptz NULL (when the connection of the row ended by disconnect or expiry; NULL while it lasts;
    the trigger `device_presence_kept` clears it on every write that changes `connected_at`, skips a heartbeat of an ended connection and never lets the row of an ended connection be deleted and writes a deleted row back as ended, also against the previous hub code, whose reads count an ended row as online during a rollout until its heartbeat leaves the online window;
    migration 0095_device_presence_kept),
    `runner_reported` boolean NOT NULL DEFAULT false (the live channel of a hub with KONZEPT E-89 judged this connection's runner version; false for a connection made before migration `20261215141500_device_runner_version`, whose device the failover sweep does not take for its version, ADR-1299),
    `reported_states` jsonb NULL (session ID → `[state, at]`, the state the last frame that named it gave and its hub time, until complete heartbeats left it out and at most the 2,000 named last; read by the watchdog alone, ADR-371; migration `20261230235500_device_reported_states`).
    Beside them it holds `before`, the same of earlier connections with a bound of 2,000 of its own (a connect moves them there, so until its first frame it may hold 4,000), and four hub times or null:
    `frame` of the newest frame, `back` of the first frame of the present connection's newest regular heartbeat (the one with the load measurement; null after one whose `sessions` was null, which does not move `frame` either), `whole` of the first frame of the newest heartbeat known to be complete, and `unsteady` since when none was known to be;
    `worked_at` jsonb NULL (session ID → the hub's time, in seconds since 1970, of the last heartbeat that named the session `working`, for 2 h and at most the 2,000 named last; a connect keeps it; read by the watchdog alone, ADR-371; migration `20261231005000_device_worked_at`),
    `operations_waiting` jsonb NULL (`{count, oldest_seconds, limit_seconds, at}`, the operations accepted for the device over two minutes ago whose start it has not reported, as the device lists show them, NULL until one ever waited; counted by the job `operations.waiting`, [KONZEPT E-101](../KONZEPT.md#e-101); migration `20261231235917_device_operations_waiting`)
  - Notes: online ⇔ `disconnected_at` NULL and heartbeat < 30 s ago; the row is never deleted: `last_heartbeat_at` is the device's last contact time (`last_seen_at` of the device lists, also while offline;
    for a device offline when migration 0095_device_presence_kept ran, the migration carries over the last contact the hub recorded in its audit as an ended row: the time the hub saw the connection end, which for an expiry lies at most the online window plus the expiry interval after the last heartbeat; only a device without an audited contact has no row);
    a connect rewrites it for the new connection; `inbox_drained` is written only by a pull without `kinds` (an older runner's; the present one always names its kinds) and kept (E-66), and the scheduler does not read it (ADR-819 §4, 03-api.md §4.6.2)
- Table: `device_enrollment`
  - Columns: `invite_id` PK, `device_id`, `request` jsonb (enrollment body incl. signatures), `created_at`, `certified_at` NULL
  - Notes: platform devices; org devices since `enroll_org` writes it (certified at once, hub migration 0064 for the org devices enrolled before, E-47)
- Table: `invite`
  - Columns: `id` text PK (= `invite_id`), `scope` CHECK in (`platform`,`org`), `kind` CHECK in (`user`,`device`), `org_id` NULL, `log_seq` int NULL, `created_by`, `created_at`, `expires_at`, `registered_user` NULL (user registered through this invitation;
    at most one), `registered_at` NULL, `used_at` NULL, `used_by` NULL, `revoked_at` NULL, `package_ct` bytea NULL, `pk_inv` NULL (public invitation key, ADR-043; required to register)
  - Notes: package deleted (set NULL) on use, revocation or expiry; an org invitation that the membership log revokes with the `remove` or demotion of its creator (`04-crypto.md` §4.7) gets `revoked_at` (the receipt time of that entry; a later `invite_revoke` of it is refused) and loses its package by the log projection, also in a rebuild, unless it was used;
    the log projection is the only writer of `revoked_at` of an org invitation (also for `invite_revoke`), and hub migration `0089_invite_creator_ended` marks the rows stored open before that rule in the same way; platform user invitations from the operator CLI also appear as `platform_entry` type `user_invite`;
    registrations without accept/genesis within 24 h are deleted and `registered_user` reset

### 2.2 Organizations, logs, keys

- Table: `org`
  - Columns: `id` PK, `private` bool, `platform_access` bool [P] (true for private orgs created from a platform invitation; else from the latest `org_platform_access` platform-log entry, ADR-026, and without one from the switch `open_platform_access`, ADR-079), `platform_access_grant` bool NULL [P] (the latest `org_platform_access` of the org;
    migration 0023), `default_wg` uuid, `created_by`, `created_at`, `log_head_seq` int, `log_head_hash` text, `rotation_pending` jsonb (list of `{scope,scope_id}`)
- Table: `org_current_name` **(new, ADR-2813)**
  - Columns: `org_id` uuid PK (no FK), `unique_name` text NULL UNIQUE CHECK (`^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$`, not the form of a UUID), `set_by` uuid, `set_at`; FK (`unique_name`,`org_id`) → `org_unique_name` (`name`,`org_id`); writer grants SELECT, INSERT, UPDATE; history trigger `org_current_name_history`
  - Notes: the unique name links carry in place of the organization's ID (`/o/<name>`), at most one row per organization, none by default and null after a removal, written by `PUT /v1/orgs/{org}/unique-name` (hub migration `20261226234000_org_unique_name`); an admin's change overwrites the row and `hub.keep_row()` keeps the old one.
    It is part of addresses and readable by the hub, unlike the display name, which stays sealed in the event `org.profile`.
    It is no column of `org` and does not refer to it: an append to the log holds the row of `org` `FOR UPDATE` and may wait for the global audit lock meanwhile, and a change of the name must not wait for it (ADR-1191).
- Table: `org_unique_name` [AO] **(new, ADR-2813)**
  - Columns: `name` text PK CHECK (the form of `org_current_name.unique_name`), `org_id` uuid NOT NULL (no FK, for the same reason), `set_by` uuid, `set_at`; UNIQUE (`name`,`org_id`); index `org_unique_name_org` (`org_id`,`set_at` DESC,`name`)
  - Notes: every unique name an organization ever had, one row per name at its first use, at most 20 per organization (`agent_hub.orgs.unique_name.MAX_NAMES`).
    A name belongs to its organization for ever, so an old link never leads to another one: the primary key decides also when two organizations take a name at once, and the current name can only name a row of its own organization.
    The writer reads and inserts; the triggers `org_unique_name_no_change` and `org_unique_name_no_truncate` refuse every other change.
- Table: `membership_entry` [AO]
  - Columns: (`org_id`,`seq`) PK, `entry_text` text (canonical JSON of the entry), `entry_hash` text UNIQUE, `type`, `by_id`, `subject_id` NULL, `received_at`
  - Notes: appended under `SELECT … FOR UPDATE` of `org` row
- Table: `platform_entry` [AO]
  - Columns: `seq` PK, `entry_text`, `entry_hash` UNIQUE, `type`, `subject_id` NULL, `received_at`
- Table: `org_member` [P]
  - Columns: (`org_id`,`principal_id`) PK, `kind` (`user`/`device`; an agent of the log never gets a row, ADR-082), `role` CHECK in (`admin`,`member`,`device`), `joined_seq`, `removed_seq` NULL, `consented` bool default true
  - Notes: `consented` false for a user that entered by `admit` (ADR-060): the org's devices are not eligible for its `CK`
- Table: `org_member_span` [P]
  - Columns: (`org_id`,`principal_id`,`joined_seq`) PK, `kind` text CHECK in (`user`,`device`), `joined_seq` integer, `removed_seq` integer NULL (CHECK `removed_seq > joined_seq`)
  - Notes: every membership of a user or device, one row per join with the entry that ended it; `org_member` keeps only the newest, which a rejoin overwrites.
    The device capacity chart counts a device in the steps of each of its memberships (`08-monitoring.md` §6.3).
    Written with `org_member` by the projection and rebuilt with it from the log; the migration copied the newest membership of every member from `org_member`.
    The earlier ones of a member that rejoined before it are written by the one-time job `orgs.fill_member_spans` at the hub's start, before the first request: per org, under its row lock, from its verified log (`agent_hub.orgs.jobs`).
    A step's `COMMIT` does not wait for the disk (`synchronous_commit` off for its transaction only); the pass ends, and the hub serves, only once every step is on the disk.
    An org whose stored log does not verify is logged, recorded in `org_member_span_fill.pending` and skipped, so the start goes on; it keeps the newest membership per member until a later pass (hourly) fills it.
    Stored entries that do not verify already stop `agent-hub rebuild-projections` and a restore, which verify every log; a damaged head in the `org` row alone is rewritten by the rebuild, after which the next pass fills the org
- Table: `org_member_span_fill`
  - Columns: `id` smallint PK (= 1), `after_org` uuid NULL, `done` boolean default false, `pending` uuid[] default empty
  - Notes: the cursor of the one-time fill of `org_member_span`: the last org done, `done` once every org is, `pending` the orgs whose log did not verify when the fill reached them (dropped once filled); written by the job's first pass (no row: the fill has not started); hub-wide state that names other orgs, so not exported
    On a hub without an org the migration `20261227003000_org_member_span_fill_seed` writes the row as `done`, so the job writes nothing there; a restored hub keeps that row
- Table: `org_access_totals`
  - Columns: `org_id` PK, `requested_at`, `counted_at` NULL, `accounts`, `admins`, `passkeys`, `removed_passkeys`, `agents`, `inactive_agents`, `sessions`, `org_devices`, `platform_devices` (integers, default 0), `run_at` NULL, `run_after` NULL, `run_counts` jsonb NULL (an array of 7 sums)
  - Notes: the totals of an organization's accounts and access that `GET /v1/orgs/{org}/access` answers (ADR-1811, `agent_hub.orgs.access_totals`, migration `20261219165512_org_access_totals`).
    An admin's first page asks for them (`requested_at`, at most once a minute); the job `orgs.access_totals` counts every organization asked for in the last ten minutes whose totals are missing, half counted or older than a minute, in steps of at most 200 members, and stores them with the moment of the count (`counted_at`).
    The running count keeps its moment, its last member and its sums in `run_*`.
    Derived from the members, passkeys, agents and sessions, replaced by the job's own steps only, class `3c` (§2.10), not exported.
- Table: `wg` [P]
  - Columns: `id` PK, `org_id`, `is_default` bool, `created_seq`, `archived_seq` NULL, `session_vm_cpus` integer (1-16, default 4: the cores of the workgroup's session VM, a size of a class table; migration `20261214082227_session_vm_cpus`, ADR-1085 D5)
- Table: `wg_access` [P]
  - Columns: (`wg_id`,`user_id`) PK, `access` CHECK in (`read`,`write`), `granted_seq`, `revoked_seq` NULL, `inherited` boolean (only with `read`; KOR-34)
  - Notes: the effective access: default wg rows created for every member; `inherited` rows give every admin `read` on every other workgroup (ADR-058); credential eligibility ignores inherited rows
- Table: `wg_device` [P]
  - Columns: (`wg_id`,`device_id`) PK, `assigned_seq`, `unassigned_seq` NULL
  - Notes: effective assignments: explicit and through the organization (ADR-075)
- Table: `list_total` ([KONZEPT E-101](../KONZEPT.md#e-101), hub migration `20261229204500_list_totals`)
  - Columns: (`list`,`scope_id`) PK, `list` CHECK in (`outdated_vms`,`device_candidates`,`org_devices`), `scope_id` uuid (a workgroup, or the organization of `org_devices`; no FK), `totals` jsonb (an object of numbers: `all`, and for `org_devices` one per choice of the filters `retired` and `kind`, such as `none.org`)
  - Notes: the totals that `GET /v1/workgroups/{wg}` with `outdated`, `GET /v1/workgroups/{wg}/device-candidates` and `GET /v1/orgs/{org}/devices` name beside their rows (`agent_hub.workgroups.totals`).
    The job `workgroups.list_totals` counts the marked ones every 2 s, one process at a time.
    While a mark of its scope stands, and before its first count, an answer leaves the total of its devices out and counts `outdated_total` from the rows it read.
    History class `3c`, not exported.
- Table: `list_total_due` (same migration)
  - Columns: `id` bigint identity PK, `list` CHECK as above, `scope_id` uuid NULL (NULL: every scope of the list); index (`list`,`scope_id`); the writer may read and delete
  - Notes: a mark per change that moves a stored total, inserted in the change's own transaction by the triggers `<table>_list_totals*` of `vm`, `wg_device`, `org_member`, `device`, `org` and `wg` (enabled always, so also in a restore) and never unique, so no writer waits for another one's mark.
    The job removes the marks it read in the transaction of its count; a change that commits meanwhile keeps its own.
    A change of a device or of an organization's platform access marks every scope.
- Table: `org_device` [P] **(new, ADR-075)**
  - Columns: (`org_id`,`device_id`) PK, `assigned_seq`, `unassigned_seq` NULL
  - Notes: assignments to the whole organization
- Table: `wg_placement` **(new, ADR-075)**
  - Columns: `wg_id` PK, `device_id`, `vm_id` NULL, `set_by`, `set_at`
  - Notes: the workgroup's default device and VM for new tasks, stored before rule [E-78](../KONZEPT.md#e-78); never applied and no longer written (only cleared)
- Table: `wg_vm_policy` **(new, ADR-112)**
  - Columns: `wg_id` PK, `vm_per_task` bool, `set_by`, `set_at`
  - Notes: a test workgroup: every task runs in a fresh VM of its own, deleted after the task (hub migration 0048)
- Table: `platform_role` [P]
  - Columns: (`user_id`,`role`) PK, `granted_seq`, `revoked_seq` NULL
  - Notes: role `inviter`, `operator` (ADR-079) or `support` (ADR-096)
- Table: `support_person` [P]
  - Columns: `user_id` PK, `active` (in the support roster of the verified platform log), `name` NULL (1–64, set by the operator), `changed_at`
  - Notes: ADR-096, hub migration 0038; rebuilt from the platform log, the name kept
- Table: `support_release` [P]
  - Columns: `wg_id` PK, `org_id`, `access` CHECK in (`read`,`write`), `granted_seq`, `granted_at`; index (`granted_at` DESC, `wg_id`) (hub migration `20261226104311_list_page_indexes`)
  - Notes: the active `support_grant` per workgroup (ADR-096), a projection of the membership log
- Table: `support_access`
  - Columns: (`wg_id`,`user_id`,`granted_seq`) PK, `first_at`
  - Notes: the first access of a support person under a release (the notification `support.access` once, written by the job from `support_access_due`)
- Table: `support_access_due` **(new, ADR-096 §5, ADR-1191)**
  - Columns: `id` PK, `org_id`, `user_id`, `wg_ids` uuid[] (at least one), `at` (the `first_at` of these accesses)
  - Notes: since hub migration `20261227101518_support_access_due`: the first accesses whose notification is still to be written, one row per request and organization, written with the rows of `support_access`.
    The job `support.tell_access` (every 5 s) writes the notifications of at most 200 workgroups per transaction, takes these off the row and removes it with the last ones.
- Table: `support_people_due` **(new, ADR-096 §5, ADR-1191)**
  - Columns: `id` PK, `joined_ids` uuid[], `left_ids` uuid[] (together at least one), `org_ids` uuid[] (at least one), `at` (the time of the append)
  - Notes: since hub migration `20270102014000_support_people_due`: the organizations still to be told that a person joined or left support, one row per platform-log append that changed the roster, written in its transaction.
    The job `support.tell_people` (woken by the append, else every 5 s) tells up to 50 organizations per transaction (owed rotations, audit, notifications), takes them off the row and removes the row with the last ones.
- Table: `platform_policy` [P]
  - Columns: `name` PK (`open_platform_access`, `open_platform_invites`), `on` bool, `seq`
  - Notes: the switches of the platform log (ADR-079, migration 0023); a switch without a row is off
- Table: `scope_epoch`
  - Columns: (`scope`,`scope_id`,`epoch`) PK, `created_at`, `created_seq` NULL
  - Notes: scope ∈ `org`,`wg`,`cred`; current = max epoch
- Table: `key_wrap`
  - Columns: (`scope`,`scope_id`,`epoch`,`recipient_id`) PK, `wrap` bytea, `wrapped_by`, `sig` bytea, `created_at`
  - Notes: insert-only by convention; `org`/`wg` wraps are deleted when the recipient is removed from the org, `cred` wraps are kept (the browser rotates `CK` away from holders it does not entitle, `06-web.md` §11 job 5, KOR-04);
    indexes: (`recipient_id`), (`recipient_id`,`scope_id`,`scope`,`epoch`) for the lowest wrapped epoch of a device's scopes from the index alone (the device pull, ADR-1191, hub migration `20261224163938_key_wrap_recipient_scope`, built concurrently)

### 2.3 Events

- Table: `scope_head`
  - Columns: `scope_id` PK, `scope` text, `seq` bigint
  - Notes: `UPDATE … SET seq = seq + 1 RETURNING seq` inside the insert transaction ⇒ gapless per scope
- Table: `event` [AO]
  - Columns: (`scope_id`,`scope_seq`) PK; `id` UNIQUE; `scope`, `org_id`, `wg_id` NULL, `task_id` NULL, `session_id` NULL, `author_id`, `author_kind` (`user`,`device`,`agent`: an own-identity agent, ADR-082), `kind`, `ref` text, `epoch`, `ts` (header), `lh` int, `header_text` text (canonical), `ct` bytea, `sig` bytea(64), `size` int, `origin_device_id` NULL, `origin_seq` bigint NULL, `received_at`
  - Notes: indexes: (`task_id`,`scope_seq`), (`session_id`,`kind`,`scope_seq`), (`kind`,`ref`), (`received_at`), (`scope_id`,`epoch`,`scope_seq`) (the first event of a held epoch for the device pull, migration 0063_device_pull_epochs);
    the exceptions to [AO] (principle 2):
    - `session.terminal` rows go through `hub.prune_terminal`
    - `browser.action` rows go through `hub.prune_browser`
    - the event contents of before 2026-12-14 that the owner's decision of 2026-12-15 names go through `hub.prune_event_contents`
    - `session.hook` and `platform.read` rows go through `hub.prune_expired_events` after 14 days ([ADR-3022](../adr/3022-what-the-hub-stops-keeping.md)); their partial index `event_expiry` is (`received_at`,`scope_id`,`scope_seq`)

    Two further indexes: (`task_id`,`scope_seq` DESC) WHERE `kind` = 'task.meta' (a task's newest `task.meta`, migration `20261211110549_task_meta_newest`) and (`task_id`,`scope_id`,`scope_seq`) WHERE `kind` = 'task.meta' (a task's first `task.meta` in its workgroup: the responsible person of the cost monitoring and the AI value overview, migration `20261214162345_event_task_meta_scope`).
    Two for the pages of events of named kinds, in page order from the index alone (ADR-1191, migration `20261224191918_event_kind_order`, built concurrently): (`scope_id`,`kind`,`scope_seq`) INCLUDE (`epoch`) and (`task_id`,`scope_id`,`kind`,`scope_seq`) INCLUDE (`epoch`).
    One for the topics of an organization by their ID (ADR-1191, #2893, migration `20261226201844_event_topics`, built concurrently): (`scope_id`,`ref`) WHERE `kind` = `topic.profile`.
    One for the runs of the platform's own CI of a task (ADR-691, LISTS-CI-RUNS, migration `20261227055624_event_ci_runs`, built concurrently): (`task_id`,`scope_id`,`ref`,`scope_seq`) WHERE `kind` = `ci.check`.
    One for the history of a task by time (LISTS-HUB-PARTS, migration `20261227094623_task_history_indexes`, built concurrently): `event_task_history` (`task_id`,`scope_id`,`received_at` DESC,`scope_seq` DESC) WHERE `kind` is `task.meta` or `task.fields`.
- Table: `event_pruned` **(new, HOT-37, ADR-111 §2)**
  - Columns: `scope_id` PK, `events` bigint, `seq_xor` bigint, `bytes` bigint, `updated_at`
  - Notes: what the event cleanups removed per scope (count, XOR of the `scope_seq`, sealed bytes), written only by `hub.prune_terminal`, `hub.prune_browser`, `hub.prune_event_contents` and `hub.prune_expired_events`;
    writer `SELECT, INSERT, UPDATE` (no DELETE: the counts only grow); exported; the restore accepts exactly the gaps it accounts for (hub migration 0051)
- Table: `event_removed` [AO] **(new, owner decision of 2026-12-15, ADR-111 addendum 2026-12-15 on event contents)**
  - Columns: (`scope_id`,`scope_seq`) PK; `id`, `org_id`, `wg_id` NULL, `task_id` NULL, `session_id` NULL, `author_id`, `kind`, `ts`, `size` int, `received_at`, `reason` (`cleanup-2026-12`), `removed_at`
  - Notes: the placeholder of every event the class `event-contents-2026-12` removed: its place and the header facts the hub stored beside the content, no content and no signature;
    written only by `hub.prune_event_contents`, writer `SELECT`; index (`task_id`,`scope_seq`) WHERE `task_id` IS NOT NULL (`GET /v1/scopes/{scope_id}/removed-events`, 03-api.md §4.4); exported (migration `20261215135002_event_contents_cleanup`)
- Table: `device_stream`
  - Columns: `device_id` PK, `last_origin_seq` bigint
  - Notes: gapless device outbox (§5)

Retention: events are kept for the lifetime of the organization, except `session.terminal`: none is kept (rule E-46,
the hub refuses the kind), the stored ones are deleted by `agent-hub storage-cleanup --apply --class terminal`, the owner's apply (ADR-111 §2;
under E-66 a recorded exception until the owner decides between E-46 and E-66, §2.10).
Size limits from `04-crypto.md` E8.

### 2.4 Tasks, sessions, VMs

- Table: `task`
  - Column `count_xid` bigint NULL (ADR-108 section 1b, #2196, hub migration `20261223094944_task_counts_kept`): the transaction that last inserted the task or changed its `state`, `status` or `urgency`, set by the trigger `task_zcount_mark` after every other BEFORE trigger.
    Since #2239 (migration `20261223162335_task_counts_by`) also a change of its `owner_id`, `assignee_id` or `topic_id`.
    The partial index `task_count_xid` (`count_xid`) WHERE `count_xid` IS NOT NULL (migration `20261223094946_task_counts_kept_index`) reads the tasks marked since the watermark of the kept counts.
    The partial index `task_count_wg_xid` (`wg_id`, `count_xid + 0`) WHERE `count_xid` IS NOT NULL (migration `20261224093005_task_counts_wg_xid_index`, built concurrently) reads those of the workgroups a counter request reads, cut before they are de-duplicated (ADR-108 section 1b).
    Its second key is an expression only that read names, so no plan of the read takes `task_count_xid` instead.
  - Partial index `task_model_access_failed` (`owner_id`, `state_at`, `id`) WHERE `state` = `failed` AND `state_reason` = `model_access_unavailable` (ADR-2431, hub migration `20261224160513_task_model_access_failed`, built concurrently): an owner's tasks that failed for want of model access, oldest failure first.
    Since #3392 only an earlier hub reads it; it stays for a rollback.
  - Partial index `task_access_failed` (`owner_id`, `state_at`, `id`) WHERE `state` = `failed` AND `state_reason` IN (`model_access_unavailable`, `combination_unavailable`) (ADR-2431, hub migration `20261227164633_task_access_failed`, built concurrently): an owner's tasks of either agent program that failed for want of an access, oldest failure first.
    It serves the credential write, which reads at most three of them (`agent_hub.sessions.model_retry.FAILED_SQL`), and the scheduler's worker and the job `scheduler.reschedule`, which read at most 21 of a marked owner's after the mark's cursor (`DUE_SQL`, table `model_retry_due`); both name the state and the reasons as constants.
  - Partial index `task_model_stopped` (`id`) WHERE `state` = `idle` AND `state_reason` IN (`model_rate_limit`, `model_overloaded`, `model_server_error`, `model_authentication_failed`) (ADR-4686, hub migration `20261231081600_task_model_stopped`, built concurrently): the tasks the model provider stopped.
    The jobs `models.refusal_wake` and `models.refused_logins` read at most 100 of them per statement (`agent_hub.sessions.model_wake.STOPPED_SQL`).
  - Partial index `task_placement_vm` (`placement_vm_id`) WHERE `placement_vm_id` IS NOT NULL (hub migration `20261224164543_task_placement_vm_index`, built concurrently, ADR-1191): the tasks that chose a VM, which a switch of the device hands to the VM's successor under the global audit lock (`agent_hub.vmswitch.service.apply_report`), one probe instead of a read of every task.
  - Columns: `id` PK, `org_id`, `wg_id`, `owner_id`, `github_identity` NULL (KOR-47), `state` CHECK in (`scheduling`,`starting`,`working`,`pending`,`unknown`,`idle`,`failed`,`closed`), `state_reason` NULL, `created_at`, `state_at`, `last_activity_at`, `closed_at` NULL, `placement_device_id` NULL, `placement_vm_id` NULL (the chosen device and VM, ADR-075 §6), `number` bigint (KOR-52:
    1, 2, 3 … per organization, set by the trigger `task_number` from `task_counter`; UNIQUE (`org_id`,`number`)), `handling` text NOT NULL default `session` CHECK in (`todo`,`session`,`orchestrator`) (ADR-1012 §1, hub migration `20261212092241_task_handling`: how the task is handled;
    a task that never had a session was set `todo`), `model_by_role` boolean NOT NULL default false (the same migration: the hub stored the task's `model_id` as the role model of its handling, ADR-1012 §4; cleared by a person's `PUT /v1/tasks/{task}/model`; while set the model is a preference: neither
- Table: required nor counted as chosen for the placement), and `session.requested_by_role` boolean NOT NULL default false (the
- Table: same migration: the session's `requested_model` is the executor model the hub chose for an orchestrator session's
- Table: child, a preference likewise)
  - Columns: title only in `task.meta` events, the main agent's name only in `task.agent_name` events
  - Columns: `open_todos` integer NOT NULL default 0, CHECK `task_open_todos` 0 to 200 (migration `20261223134000_pull_records`, [pull request records](../pull-request-records.md)): the open rows of `task_todo_item` of the task, changed only by `agent_hub.records.store` in the transaction of the to-do, so no read counts
  - Column `opener_id` uuid NULL (ADR-1010 section 3, hub migration `20261226141110_task_opener`): the author of the task's first `task.meta` by a user or an agent in its workgroup, written with the task and never changed; no foreign key, as `owner_id`.
    NULL for a task captured by `person.request` or `task.capture`, for one without such an event and for an older one until the job `costs.openers` has entered it (`agent_hub.costs.openers`, 200 tasks per step); the reads of the costs then look the event up.
  - Column `agent_program` text NOT NULL (hub migration `20261231053644_task_agent_program`, KONZEPT E-101): the agent program the task runs, which every task row of the API names (contracts/changes/TASK-AGENT-PROGRAM.md).
    It is the program of the task's combination (`hub.task_combination`, ADR-1027), else the first program, the column's default, which a task without a combination runs.
    The trigger `task_combination_program` writes it after the insert of a combination and after an update of its program, for every writer, so no read derives it; the migration entered it for every task stored before.
    Exported with the task.
- Table: `org_task_handling`
  - Columns: `org_id` PK (no FK), `orchestrator_model`, `executor_model`, `session_model` (model IDs, 1-128 characters), `default_handling` CHECK in (`todo`,`session`,`orchestrator`), `set_by`, `set_at`; writer grants SELECT, INSERT, UPDATE; history trigger `org_task_handling_history` (hub migration `20261212092241_task_handling`, ADR-1012 §4)
  - Column `default_modes` (hub migration `20261227204500_org_default_modes`, ADR-1417 addendum "The default is a setting"): text array, default empty, CHECK exactly `{}` or `{coordinator}`, never a nested list (hub migration `20261228012000_org_default_modes_flat`)
  - Notes: the organization's role models and preselected handling; no row = DFX's defaults; written only by `agent_hub.handling.settings`; exported with the org
- Table: `task_transition` [AO]
  - Columns: (`task_id`,`seq`) PK, `state`, `reason`, `at`, `by_id`
- Table: `task_link`
  - Columns: `id` PK, `org_id`, `from_task_id` FK `task` ON DELETE CASCADE, `to_task_id` FK `task` ON DELETE CASCADE, `kind` CHECK in (`relates`,`blocks`,`duplicates`), `created_by`, `created_at` (organization and user without a foreign key, like `task`); CHECK `from_task_id` <> `to_task_id`;
    unique index `task_link_pair` (LEAST(`from_task_id`,`to_task_id`), GREATEST(`from_task_id`,`to_task_id`), `kind`) (one link of a kind per unordered pair: `relates` both ways would be the same link, mutual `blocks`/`duplicates` contradict); indexes `task_link_from` (`from_task_id`) and `task_link_to` (`to_task_id`);
    at most 1000 links per task (checked by the hub under the row locks of both tasks) (hub migration `0082_task_links`, ADR-455 §4)
  - Notes: a link between two tasks of one organization: IDs, a code and a time only; `blocks` reads "is blocked by" and `duplicates` "is duplicated by" from `to_task_id`; written only by `agent_hub.tasks.links`
- Table: `task_pin`
  - Columns: `id` PK (UUIDv7), `user_id`, `task_id`, `org_id`, `pinned_at`, `unpinned_at` (null while open; user, task and organization without a foreign key); unique `task_pin_open` (`user_id`,`task_id`) WHERE `unpinned_at` IS NULL, indexes `task_pin_user` (`user_id`,`org_id`,`pinned_at` DESC) WHERE `unpinned_at` IS NULL and `task_pin_task` (`task_id`);
    writer grants SELECT, INSERT, UPDATE (hub migration `0096_task_pins`, ADR-715)
  - Notes: a pin of a task by a person in "Who started whom" (the hub lists a pinned task first): IDs and times only, stored centrally (rule E-50) so the same order holds in every browser and the agent tool;
    an unpin sets `unpinned_at` and keeps the row, a new pin adds a row (a choice of this design, not a demand of E-66); only open pins count; written only by `agent_hub.sessions.starts`; exported with the org
- Table: `task_watcher`
  - Columns: `id` PK (UUIDv7), `task_id`, `org_id`, `user_id`, `since`, `source` CHECK in (`manual`,`creator`,`assignee`,`mention`,`rule`), `ended_at` NULL, `ended_by` NULL (task, organization and users without a foreign key, like `task_pin`); CHECK `ended_at` and `ended_by` both or neither, CHECK `ended_at` >= `since`;
    unique `task_watcher_open` (`task_id`,`user_id`) WHERE `ended_at` IS NULL, indexes `task_watcher_list` (`task_id`,`since` DESC,`id` DESC) WHERE `ended_at` IS NULL and `task_watcher_user` (`user_id`,`task_id`); writer grants SELECT, INSERT, UPDATE (hub migration `20261211180947_work_watchers`, ADR-906 §9)
  - Notes: who watches a task, since when and why: by choice or added by another person (`manual`), as its creator, as an assignee, as a mentioned person, by a rule's action (`rule`, ADR-906 §8) – IDs, a code and times only.
    Ending a watch sets `ended_at` and `ended_by` and keeps the row, watching again adds a row (a choice of this design, not a demand of E-66); at most 200 open rows per task, decided under the task's row lock; a list, a count and a notification take only a watcher who reads the task at that moment (ADR-906 §12, invariant 2);
    written only by `agent_hub.watchers.store`, and only while the feature `work_management` is on; exported with the org
- Table: `task_mention`
  - Columns: `id` PK (UUIDv7), `org_id`, `task_id`, `event_id`, `user_id`, `by_id`, `at` (all without a foreign key); unique `task_mention_once` (`event_id`,`user_id`), index `task_mention_task` (`task_id`); writer grants SELECT, INSERT only, so the table is append-only by its grant (hub migration `20261211180947_work_watchers`, ADR-906 §9)
  - Notes: whom the client that stored an event of a task named as mentioned in it (`POST /v1/tasks/{task}/mentions`, 03-api.md §4.6): the hub cannot read the sealed text, so it keeps who (`user_id`) was named by whom (`by_id`) for which event, once per event and person, so a repetition notifies nobody twice; written only by `agent_hub.watchers.mentions`; exported with the org
- Table: `session`
  - Columns: `id` PK, `task_id`, `org_id`, `wg_id`, `owner_id` (task owner), `github_identity` NULL (KOR-47), `device_id` NULL, `vm_id` NULL, `parent_session_id` NULL, `origin_operation_id` NULL, `depth` int (0 = main), `state` (§2.4.1), `state_reason` NULL (of a subagent `requested` without a device: why the scheduler's last judgment placed it nowhere,
    NULL while none could judge it, ADR-2928), `model_access` CHECK in (`subscription`,`api_key`,`platform`) NULL, `model_id` NULL, `agent_kind` default `claude-code`,
    `agent_version` NULL, `estimate_ms` int NULL, `created_at`, `ready_at` NULL, `first_working_at` NULL, `ended_at` NULL, `context_restore` CHECK in (`restored`,`fallback`) NULL, `context_reason` NULL (closed list `contracts/common.json#/$defs/context_reason`), `interrupted_at` NULL, `interruption_ended_at` NULL, `failover_of` NULL, `redeliver_event_id` NULL, `restore_object` NULL (KOR-58),
    `orchestrator_at` timestamptz NULL (KOR-57, hub migration 0032: the task owner's latest request to make the session the main orchestrator, `11-agent-access.md` §11), `recovery_of` NULL, `recovery_cause` NULL, `recovery_attempt` smallint NULL, `placed_at` NULL (HOT-51, migration 0059), `local_seen_at` timestamptz NULL,
    `local_control` CHECK in (`interrupt`,`stop`) NULL (the last call of a local session's starter's agent and a control kept for it; ADR-308 second revision, hub migration 0065;
    history only since ADR-484 and migration `0076_local_sessions_removed`, nothing writes them), `requested_model` text NULL (the model a subagent asked for, `child_model` of the registration of its `subagent.request`: the hub decides the child's model access for it as a required model;
    ADR-818 §5, hub migration 20261210100511_access_orders),
    `subagent_setting_model` text NULL (the model a child took from its owner's setting for subagents, `user_settings.subagent_model_id`, when the hub created it: a required model before the task's, kept with the child so that a later change of the setting changes no existing child;
    NULL for a main session, for a child whose request named a model, for a child of a task handled by `orchestrator` (ADR-1012 §4) and while the setting was null;
    [ADR-1032](../adr/1032-a-personal-model-for-subagents.md) §2, hub migration `20261212110636_subagent_model`),
    `retry_of` uuid NULL (for the hub's next attempt of a child a device refused with `capacity_exhausted` before it worked, the first child of the chain - the session ID the parent holds; set once with the row, `agent_hub.sessions.child_retry`, hub migration `20261215151500_session_retry_of`),
    `bound_family` CHECK in (`claude`,`openrouter`) NULL, `bound_model_id` NULL (ADR-791, hub migration `0101_session_model_binding`: the provider family and model the session is bound to, set once - by the hub with its first order of a model access that a runner carries out (ADR-818 §11, `agent_hub.models.access.bind`:
    the family of the ordered access and the model the session runs there), else by its first transition that reports a model access (a runner that chooses itself) - `subscription`/`api_key` are `claude`, `platform` is `openrouter` - and never changed afterwards, which the trigger `session_binding_fixed` enforces; `bound_model_id` NULL is the family's default model;
    read as `session_row.binding` and handed to the device as `binding`, to a successor with `failover_of` as well, and the parent's binding to a child whose parent runs on another device for which neither its task,
    its request (`requested_model`, ADR-818 §5) nor its owner's setting for subagents (`subagent_setting_model`, ADR-1032) named a model while the child has no binding of its own, ADR-631 §7;
    the child's device still drops a listed binding for a child whose request named a model, as its safeguard)
  - Column `join_vm_id` text NULL, no default and no FK ([ADR-3028](../adr/3028-a-new-session-joins-a-running-session-vm-of-its-program.md), hub migration `20261226193304_session_join_vm`): the running session VM the hub named for the session when it placed it, the ID of a row of `vm`.
    It is written with the device, under the global audit lock (`agent_hub.sessions.lifecycle.place`, `agent_hub.sessions.child_retry`, `agent_hub.operations.children.create_child`), and stays as written; the VM the session runs on is `vm_id`.
    NULL for a session that needs a new or a restarted VM, for one that waits for a device and for every session placed before the migration, which fills no row.
    While it is set the session reserves no VM on its device (`agent_hub.scheduler.diskroom`, `agent_hub.operations.placement.BOOKED_SQL`).
  - Partial index `session_vm_suspended` (`vm_id`) WHERE `state` = 'suspended' AND `vm_id` IS NOT NULL (built concurrently, hub migration `20261226193305_session_vm_indexes`): the suspended sessions of a VM.
    It serves the programs of a session VM (`agent_hub.scheduler.sessionvms.STATEMENT`), because a suspended session comes back to its VM.
  - Partial index `session_vm_pending` (`wg_id`, `device_id`) WHERE `vm_id` IS NULL AND `device_id` IS NOT NULL AND `state` IN (`requested`,`vm_assigning`) (built concurrently, the same migration): the placed sessions whose VM is not known yet.
    The same statement reads the VMs on their way from it.
  - Partial index `session_join_failed` (`join_vm_id`, `ended_at`) WHERE `state` = 'failed' AND `join_vm_id` IS NOT NULL (built concurrently, the same migration): the failed sessions of a VM the hub had named for them.
    The same statement reads from it whether a VM refused a session within the last two minutes.
  - Partial index `session_live` (`id`) WHERE `state` NOT IN (`stopped`,`failed`) (rule E-87, hub migration `20261215134311_session_live`): the reads of the live sessions' access orders by their access key (`agent_hub.models.limits._SESSIONS`, `_UNDECIDED`, `_UNSERVED`) start from the live sessions, not from every order ever made.
    `_SESSIONS` reads only the live sessions of the owners and devices its keys name and the orders whose own key it names (`session_access_placed`).
  - Partial index `session_device_occupying` (`device_id`) WHERE `state` IN (`requested`,`vm_assigning`,`vm_ready`,`sandbox_ready`,`agent_starting`,`prompt_delivering`,`working`,`idle`,`resuming`,`stopping`): the sessions that take a place on a device, children included.
    It serves the occupancy count of every placement (`agent_hub.scheduler.occupancy.COUNTS`, ADR-1452); built concurrently, hub migration `20261216220500_central_build_device`.
  - Partial index `session_device_pending` (`device_id`, `wg_id`) WHERE `vm_id` IS NULL AND `state` IN the states of `session_device_occupying`: the sessions that take a place on a device and have no VM yet.
    It serves the pending count of the scheduler's candidates (`agent_hub.scheduler.load._rows`), read for every placement and every central work start admission, and the sessions on their way to a VM (`agent_hub.scheduler.sessionvms.STATEMENT`); built concurrently, hub migration `20261218125813_admission_pending_and_release_marks`.
  - Partial index `session_vm_awaited` (`device_id`, `coalesce(placed_at, created_at)`) INCLUDE (`wg_id`, `parent_session_id`, `state`, `placed_at`, `created_at`, `id`, `task_id`, `join_vm_id`) WHERE `vm_id` IS NULL AND `state` IN the states of `session_device_occupying`: the same sessions by the time of their placement.
    It serves the reservations of every placement (`agent_hub.scheduler.diskroom.RESERVED_SQL`), which count such a session for 120 seconds (ADR-2928) and need its program and its joined VM (ADR-3028).
    Built concurrently, hub migration `20261226193305_session_vm_indexes`, in the place of `session_device_awaited`.
  - Partial index `session_release_requested` (`device_id`, `release_requested_at`) WHERE `release_requested_at` IS NOT NULL: the sessions whose release was asked, by device and time.
    It serves the count of a device's releases of the last round (`agent_hub.capacity.rebalance.requested_lately`); built concurrently, hub migration `20261218125813_admission_pending_and_release_marks`.
  - The column `parent_device_id` (below, #2046) kept on every child by triggers (ADR-1191, hub migration `20261224133000_session_parent_device_kept`).
    `session_parent_device` (BEFORE INSERT or UPDATE OF `parent_session_id`, `parent_device_id`) reads it from the parent's row, and `session_children_device` (AFTER UPDATE OF `device_id` when it changed) writes it into the parent's children.
    So also the hub's retry attempts (`agent_hub.sessions.child_retry`) carry it; NULL for a main session and for a child that ended more than two hours before the migration and was not waiting.
    The migration filled only the children the listing can still return, those without an end or ended within the last two hours (the listing's hour, `agent_hub.operations.remote.RECENT`, and one hour for clock skew), so its fill writes no row of the ended history.
    At the volume of `tests/platform/hub/operations/test_remote_children_timing.py` (308,102 sessions, 104,051 children) it wrote 4,070 rows in 118 and 180 ms (two runs, the BEFORE trigger active, inside the migration's lock); the unbounded fill wrote 104,051 rows in 2,337 and 2,781 ms (measured 2026-12-21 on a work VM with 1 CPU and 2 GiB, PostgreSQL 16).
  - Partial index `session_remote_child` (`parent_device_id`, `ended_at`) WHERE `parent_device_id` IS NOT NULL AND `parent_device_id` IS DISTINCT FROM `device_id`: the children that run on another device than their parent, by the parent's device and their end (NULL while they run).
    It serves `remote_children` of the device state (`agent_hub.operations.remote.LISTING_SQL`): the device's remote children without an end and those that ended within the hour as two ranges, each parent probed by its primary key, never the sessions the device ran before nor the other devices' children (ADR-1191); built concurrently, hub migration `20261224133001_session_remote_child`.
  - Partial index `session_device_open` (`device_id`, `created_at`, `id`) WHERE `state` NOT IN ('stopped', 'failed'): the device's sessions that have not ended, in the order of their age.
    It serves the reads of the device state that start from the device's live sessions (`agent_hub.device.state.LIVE_SQL`, the profiles and the failovers), which probed every live session of the hub without it (ADR-1191); built concurrently, hub migration `20261221143853_session_device_open`.
  - Partial index `session_child_active` (`active_at`, `id`) WHERE `parent_session_id` IS NOT NULL: the subagents by their newest transition.
    It serves the search of the job `notifications.wake_steps` for the turns of subagents that ended since its last pass (ADR-4685); built concurrently, hub migration `20261231071100_step_wake_indexes`.
  - Partial index `session_main_rested` (`active_at`, `id`) WHERE `depth` = 0 AND `state` IN ('idle', 'suspended'): the resting main sessions by their newest transition.
    It serves the same search for a main session whose rest its device reported late (ADR-4685); built concurrently, hub migration `20270101031600_session_main_rested`.
  - Partial index `session_overflowed` (`task_id`, `created_at` DESC, `id` DESC) WHERE `state` = `failed` AND `state_reason` = `context_overflow`: a task's sessions that failed for an overflowed context, newest first.
    It serves `overflowed_sessions` of the device state (`agent_hub.contexts.start_failures.OVERFLOWED_OF_SQL`, which names the state and the reason as constants), read from the index alone and never through the task's other sessions (V1, ADR-1191); built concurrently, hub migration `20261223025214_session_overflowed`.
  - The sequence `placement_turn` (writer USAGE, hub migration `20261217120940_placement_turn`): the round of every placement decision, the tie key of equal devices (`agent_hub.scheduler.occupancy.next_turn`); it only grows.
  - Notes: `context_*`: how a main session continued the conversation (ADR-072 §7, KOR-33): `fallback` always with a fallback reason (`context_missing`, `context_invalid`, `context_unavailable`, `version_incompatible`, `restore_failed`, `model_family_changed` - the checkpoint's session was served across provider families, ADR-791, hub migration `0101_session_model_binding`;
    `context_overflow` - the checkpoint's session failed `context_overflow`, ADR-064 section 1a, hub migration `20261210234751_context_overflow_fallback`);
    `restored` with no reason or `workspace_partial`/`workspace_omitted`/`golden_switch` (the session's VM was switched to a newer golden while it was paused, ADR-093 §4)/`workspace_from_git`/`workspace_unsaved` (a checkpoint without workspace: the code comes back from git, and with `workspace_unsaved` changes git did not hold are lost or were not counted;
    ADR-072 addendum 2026-12-12, hub migration `20261212145950_context_reason_from_git`); null with no reason (checked by the constraint `session_context_reason`)
  - Column `active_at` timestamptz NOT NULL (V57, #2093, hub migration `20261222182519_session_active_order`): the `received_at` of the session's newest transition (highest `seq`), else its `created_at`; the order of the visible sessions of `GET /v1/monitoring/overview`.
    The trigger `session_active_at` sets it before every insert from the transitions the session has; the transition writer (`agent_hub.sessions.transitions._UPDATE_ALL`) sets it with the session's new state.
    The constraint trigger `session_transition_active_at` (deferred to the commit) moves it to the newest added transition for every other writer; both triggers are enabled always, and a restore (`agent_hub.restoring`) writes it as exported.
  - Partial indexes `session_wg_active` (`wg_id`,`active_at` DESC,`id` DESC) WHERE `ended_at` IS NULL (the newest open sessions of a workgroup) and `session_wg_ended` (`wg_id`,`ended_at`) WHERE `ended_at` IS NOT NULL (the sessions of a workgroup that ended since a time), the same migration.
  - Partial index `session_wg_vm_active` (`wg_id`,COALESCE(`vm_id`,''),`active_at` DESC,`id` DESC) WHERE `ended_at` IS NULL (ADR-1191, V57, #2854, built concurrently, hub migration `20261227062147_session_wg_vm_active`).
    It finds the newest open sessions of a workgroup on one VM, or without one, for the unassigned entries of `GET /v1/monitoring/overview`.
  - Partial index `session_origin_first` (`origin_operation_id`) WHERE `origin_operation_id` IS NOT NULL AND `retry_of` IS NULL (ADR-1191, #2307, built concurrently, hub migration `20261223174512_session_origin_first`).
    It replaces `session_origin_operation` of `20261223114939_session_origin_operation`, which the later migration `20261223174513_session_origin_operation_drop` drops once the new index exists.
    It finds the first child of a repeated registration of an accepted `subagent.request` (`agent_hub.operations.children.child_of`), at most one entry instead of a read of every session.
    The next attempts of a refused child (`agent_hub.sessions.child_retry`), which carry the same `origin_operation_id`, stay out of it.
  - Partial index `session_waiting_first` (`created_at`, `id`) WHERE `device_id` IS NULL AND `state` = `requested` AND `parent_session_id` IS NOT NULL AND `retry_of` IS NULL (ADR-1191, #2046, built concurrently, hub migration `20261223212858_session_waiting_first`): the first children that wait without a device, oldest first; read by the sweep's batch (`child_retry.LEFTOVER_SQL`).
    While the hub switch `child_anywhere` is off each one is left from a time it was on; the background job reads at most a batch of them per pass from it, from where its last pass stopped, and ends them.
    Its statement (`agent_hub.sessions.child_retry.LEFTOVER_SQL`) takes the position as the index's own condition, with `LIMIT` and no other filter; no other read of the waiting sessions takes them (`agent_hub.scheduler.reschedule.FIRSTS_OUT`).
  - Partial index `session_waiting_ordinary` (`wg_id`, `created_at`, `id`) WHERE `device_id` IS NULL AND `state` = `requested` AND (`parent_session_id` IS NULL OR `retry_of` IS NOT NULL) (ADR-1191, #2046, built concurrently, hub migration `20261223230756_session_waiting_ordinary`).
    It holds exactly the waiting sessions the read of `agent_hub.scheduler.reschedule.FIRSTS_OUT` lets through, by workgroup and in their order, so the reads while the switch is off - the pass of a workgroup's waiting sessions and the read of the workgroups with waiting sessions - examine no first child that waits, however many wait.
    No request runs such a read, with the switch on or off (ADR-2431): `PUT /v1/tasks/{task}/placement` queues its workgroup on the scheduler's background thread after its commit (`agent_hub.scheduler.signals.on_waiting`, `on_workgroup`).
  - Partial index `session_task_live` (`task_id`) WHERE `state` NOT IN (`stopped`, `failed`) (ADR-1191, #2046, built concurrently, hub migration `20261224093000_session_task_live`): the sessions of a task that have not ended.
    It is read by the needs of moving tasks (`room.NEED_VMS`, `room.NEED_BOOKED`) and by the registration's count of a task's sessions up to its bound (`placement.LIVE_OF_TASK_SQL`, at most the hub setting `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` of entries).
  - Partial index `session_unsettled` (`task_id`) of the live sessions that start, work or wait by their own columns or whose stored `meaning` has the kind `work`, `wait` or `unknown` (ADR-4759, built concurrently, hub migration `20270101161500_session_unsettled`, condition `agent_hub.sessions.work.UNSETTLED_SQL`).
    By it the job `operations.expire` finds the task of a wait or a meaning nobody stored yet.
  - Partial index `session_release_open_task` (`task_id`) WHERE `release_requested_at` IS NOT NULL AND `release_closed_at` IS NULL (ADR-1191, #2046, built concurrently, hub migration `20261224093001_session_release_open_task`): the open release marks of a task.
    The batched read of the needs of the tasks a move books (`agent_hub.capacity.room.need_many`: `NEED_VMS`, `NEED_BOOKED`) reads a task's work VMs, open marks and next sessions without a VM through them, never the sessions the task ended.
  - Column `parent_device_id` uuid NULL, no FK (ADR-1191, #2046, hub migration `20261224093003_session_parent_device`): the device the parent runs on, which `agent_hub.operations.children.create_child` writes with every child a `subagent.request` creates.
    Since #1894 the triggers of `20261224133000_session_parent_device_kept` (above) set it from the parent's row on every insert of a child, the hub's next attempt of a refused child included, and move it when the parent's device changes; their fill wrote the children without an end or ended within two hours.
    NULL for a main session, for a child whose parent has no device, and for a child that ended before that fill's window and was not waiting under #2046's back-fill.
  - Partial index `session_waiting_parent_device` (`parent_device_id`) WHERE `device_id` IS NULL AND `state` = `requested` AND `parent_session_id` IS NOT NULL AND `retry_of` IS NULL (ADR-1191, #2046, built concurrently, hub migration `20261224093004_session_waiting_parent_device`): the first children that wait without a device, by their parent's device.
    The registration counts a device's entries up to the hub setting `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING` (`placement.WAITING_OF_DEVICE_SQL`, at most 1000 entries), so the waiting children the device state of that device lists stay within that setting.
- Table: `operation_count` (V54, #2841, #3168, hub migrations `20261226160742_operation_counts` and `20261227042009_count_weeks`)
  - Columns: (`wg_id`,`hours`,`start`,`type`,`state`,`error_code`) PK, `hours` smallint CHECK in (1,24,168), `start` (the UTC hour, the UTC day or the seven days counted from 1970-01-01), `error_code` text (`''`: none), `operations` bigint: the folded number of operations of the workgroup created in that part.
    The PK carries `operations`, so a period is read from it alone; a vacuum runs every 10000 changed or inserted rows.
  - Partial index `operation_count_empty` (`wg_id`) WHERE `operations` = 0: the rows a fold removes.
  - The number of an hour is its row plus the rows of `operation_count_delta` of that hour; a day and seven days are the sums of their hours.
  - Written only by `hub.operation_count_fold(rows)` (owner's rights, an advisory lock), which the job `analysis.operation_counts` calls every 10 s in steps of at most 1000 delta rows: it deletes the rows, adds their sums here and removes a number that reaches 0.
  - Writer gets `SELECT` only; derived from `operation`, so no export carries it (`agent_hub.backup.tables.EXCLUDED`); a restore fills it before it commits.
  - Notes: `GET /v1/device/workgroups/{wg}/operations?group_by=type` counts a period from the seven days, days, hours and deltas and reads only the parts of an hour at both ends from `operation` (`agent_hub.analysis.counts`).
- Table: `operation_count_delta` (V54, #2841, hub migration `20261226160742_operation_counts`)
  - Columns: `id` bigint identity PK, `wg_id`, `hour`, `type`, `state`, `error_code` text (`''`: none), `operations` bigint (the change of the number); index `operation_count_delta_wg` (`wg_id`,`hour`).
  - Inserted only by the trigger function `hub.operation_count_delta` (owner's rights) after every statement that inserts, updates or deletes operations (statement triggers `operation_count_delta`, `operation_count_delta_change`, `operation_count_delta_delete` with their transition tables, enabled always).
  - Each statement inserts one row per number it changes, none for an update that changes none of the counted columns, so no writer updates or locks a shared row.
  - Writer gets `SELECT` only; the fold deletes the rows (retention by the job), no export carries them: a restore inserts the operations and the trigger counts them again as delta rows.
- Table: `session_figure` (V54, #2866, hub migration `20261226123000_session_figures`)
  - Columns: `session_id` uuid PK, `wg_id`, `task_id`, `started_at` (the session's `created_at`), and as bigint `requests`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `cost_micro_usd` (from `usage_counter`), `charged_micro_usd` (from `charge`), `ended_ms` (the runtime of an ended session, else 0), `operations`, `failed_operations` (from `operation`).
  - Index `session_figure_wg` (`wg_id`,`started_at`) carries every other column, so a period is read from it alone; index `session_figure_task` (`task_id`).
  - A session gets its row from the trigger of `session`; its figures are that row plus the rows of `session_figure_delta` of the session.
  - The trigger takes the figures of the row from `usage_counter`, `charge` and `operation` when a session is inserted or its ID changes, and the same statement deletes the changes of it that wait (#3000, hub migration `20261226190500_session_figure_identity`); so a session that comes back has its figures again.
  - A session that is deleted or takes another ID waits for a running step of the fold, by the fold's advisory lock (hub migration `20261227042814_session_figure_waiting`); no other write does, and the hub makes neither.
  - Its figures change only by `hub.session_figure_fold(rows)` (owner's rights, an advisory lock), which the job `analysis.session_figures` calls every 10 s in steps of at most 1000 delta rows.
    It leaves the changes of a session without a row until that row is there (`20261227042814_session_figure_waiting`), and those of a session whose row another transaction holds until a later pass, so it waits for no writer.
    A step looks at the first 20,000 waiting changes of sessions with a row (20 times its number of changes) and takes up to 1000 of sessions no other transaction holds (`20261227073010_session_figure_locked`).
    So when changes of held sessions fill these 20,000, or nearly, the changes behind them wait for a later pass.
    After that transaction ended a pass takes the changes in their order, at most 1000 steps of 1000, so more than a million in front take several passes.
    Every read adds the waiting changes, so the figures are right meanwhile.
    The changes of sessions without a row do not count among the 20,000, so a step takes longer the more of them lie in front; no code of the hub deletes a session.
  - Writer gets `SELECT` only; derived, so no export carries it (`agent_hub.backup.tables.EXCLUDED`) and the triggers fill it again in a restore.
  - Notes: `GET /v1/device/workgroups/{wg}/usage` reads its figures from it (`agent_hub.analysis.figures`).
- Table: `session_figure_delta` (V54, #2866, hub migration `20261226123000_session_figures`)
  - Columns: `id` bigint identity PK, `session_id`, and the ten figures of `session_figure` as the changes not folded yet; index `session_figure_delta_session` (`session_id`).
  - Inserted only by the trigger functions `hub.session_figure_session`, `hub.session_figure_usage`, `hub.session_figure_charge` and `hub.session_figure_operation` (owner's rights, enabled always), and only by a statement that changes a figure; a usage counter that moves to another session takes its figures with it (#3000).
  - Writer gets `SELECT` only; the fold deletes the rows (retention by the job), no export carries them.
- Table: `task_figure` ([ADR-477](../adr/477-what-every-task-has-consumed.md) section 4, #4196, hub migration `20261229023000_task_figures`)
  - Columns: `task_id` uuid PK (FK `task`, deleted with it), `wg_id`, and as bigint `tokens`, `value_micro_usd`, `core_ms`, `memory_peak_bytes`, `runtime_ms`, `equivalent_micro_usd`; `core_ms` and `memory_peak_bytes` are NULL while never measured.
  - Six indexes, one per order of the task list: `wg_id`, the figure descending (one never measured as -1), `task_id` descending.
  - A task gets its row from the trigger `task_figure_task` of `task` (enabled always).
  - The job `consumption.task_figures` computes the figures every 30 s: of each task with a session that runs or ended within the last hour, and of the next 1,000 tasks of a walk over all of them; it writes only the rows that changed.
    It looks for the tasks at work in portions of 100 sessions.
    A statement of the figures takes at most 25 tasks with together at most 100 sessions, counted at the start of the pass, and commits by itself; the sessions and work VMs with rollups not folded yet come from `metric_latest`.
    A task with more than 25 of them or more than 100 sessions is read in parts of 25 of them, of 100 sessions (their IDs too) and of 300 folded totals, all in one snapshot, and written afterwards.
  - Writer gets `SELECT` and `UPDATE`; derived, so no export carries it (`agent_hub.backup.tables.EXCLUDED`): after a restore the walk fills it.
  - Notes: `GET /v1/workgroups/{wg}/tasks` with an order by a consumption figure reads its page from it (`agent_hub.consumption.figures`).
- Table: `model_name` (KONZEPT E-101, #4241, hub migration `20261229060700_model_name`)
  - Columns: `model_id` text PK, `label` text: the name the hub's model catalog gives the model, of every provider alike, withheld and retired models included.
  - The job `models.names` (`agent_hub.models.names`) writes it from the catalog of the configuration before the hub serves and every hour; it writes only what changed.
    A model that left the catalog keeps its row, so a session that ran on it keeps its name.
  - Writer gets `SELECT`, `INSERT` and `UPDATE`; derived, so no export carries it (`agent_hub.backup.tables.EXCLUDED`): a restored hub fills it at its start.
  - Notes: every answer with `model_label` reads the name in the statement that reads the model.
- Table: `org_model_list` (KONZEPT E-101, ADR-5092, hub migration `20270101113202_org_model_list`)
  - Columns: (`org_id`, `user_id`) PK, `listed` jsonb object null, `due_at` null, `computed_at` null, `access_keys` jsonb array (default `[]`), `joined_seq` integer null, `failed_at` null.
  - Notes: the model list of an organization for one of its members as `GET /v1/orgs/{org}/models` shows it, one row per organization and active human member.
    The jobs `models.lists_named` and `models.lists` alone write it (`agent_hub.models.lists`).
    The first computes a row when a write that changes it is committed (KONZEPT E-105): a change of the person's settings or records of model access, an entry of an organization's log, a reading or a limit of an access the row read, a device of the organization that goes online or offline, connects anew or changes its state, a DFX key issued or revoked.
    It also computes a row at the time `due_at`, the earliest time the answer names (an `until` or the day a model is retired), for which its loop waits.
    The second computes every row after the start of the hub and after a write of a record, its use, the epoch of an owner's key, the platform log, a central certificate or a platform device (ADR-5092 decision 13 holds the table of every input), and every 60 s the rows older than that: the safety net, which logs a change no event named (`models.lists_event_missed`).
    `access_keys` holds the access keys whose readings and limits the computation read (`own:<owner>`, the ID of a subscription record): a write that names one of them names the rows that depend on it.
    The request shows the row as it is while it is younger than five minutes, and an older one while the jobs lived all the time since it was computed (`org_model_list_alive` below).
    Hub migration `20270102073147_org_model_list_valid` (ADR-5092 decision 16) adds `joined_seq`, the membership the row was computed for (`org_member.joined_seq`, read before the computation), and `failed_at`, the time at which a computation of the pair began that failed.
    The request shows a row only to the membership the pair has now, and a row with `failed_at` only while it is younger than five minutes; the row of a computation that began after the failure clears `failed_at`.
    The same migration lets `listed` and `computed_at` be null, both or neither: a failure of a pair without a row is kept as a row that carries it alone, which holds no list and is shown to nobody.
    A row without `joined_seq`, from before that migration, is shown to nobody until it is computed again.
    After the commit of a row that is new, says something else than the one before or follows one that was not answered when it was stored, the job sends the frame `org_models` to the person (03-api.md §5), so an open page reads the list again; the statement that stores the row compares it with the one before.
    Hub migration `20270101113202_org_model_list`, which creates the table, also adds the index `access_pending_personal` on `access_pending` (`user_id`, `requested_at`) for the occasions `owner` and `credential`, by which the job finds a person's kept changes.
    Hub migration `20270101235528_model_list_indexes` adds the partial index `org_model_list_due` (`due_at`, where it is set), by which the job reads the earliest time a row names, and the index `access_candidate_owner` on `access_candidate` (`owner_id`), by which it finds the organizations that show a record of a named organization or of its members.
  - Writer gets `SELECT`, `INSERT` and `UPDATE`; derived, no history, in no export (`agent_hub.backup.tables.EXCLUDED`): the job's first passes fill it again.
- Table: `org_model_list_alive` (ADR-5092 decision 14, hub migration `20270102023127_org_model_list_alive`)
  - Columns: `only_row` PK (always true), `since`, `alive_at` (never before `since`).
  - Notes: the one mark by which the job `models.lists` says that it lives.
    It stores the hub clock as `alive_at` in every pass, once it has read its pairs and what they share, and within a long pass once a minute; a pass that fails before that renews nothing (ADR-5092 decision 16).
    `since` is the time from which `alive_at` was never older than five minutes; a pass that finds it older sets `since` to its own time, and the first mark of a hub sets it five minutes before.
    `GET /v1/orgs/{org}/models` answers a row of `org_model_list` older than five minutes while `alive_at` is younger than that and the row is not from before `since`.
  - Writer gets `SELECT`, `INSERT` and `UPDATE`; derived, no history, in no export (`agent_hub.backup.tables.EXCLUDED`): the job's first pass begins it anew.
- Table: `session_open_count` (V57, #2093, hub migration `20261222182519_session_active_order`)
  - Columns: (`wg_id`,`vm_id`) PK, `vm_id` text (`''`: the sessions without a VM), `sessions` integer: the folded number of open sessions (`ended_at` IS NULL) of the workgroup with that VM.
  - The number of open sessions is this total plus the rows of `session_open_delta` of the same workgroup and VM.
  - Written only by `hub.session_open_fold()` (owner's rights, an advisory lock), which the job `monitoring.session_counts` calls every 10 s: it deletes the delta rows its snapshot sees, adds their sums here and removes a total that reaches 0.
  - Writer gets `SELECT` only; derived from `session`, so no export carries it (`agent_hub.backup.tables.EXCLUDED`).
  - Notes: `GET /v1/monitoring/overview` counts the visible open sessions and those without a listed VM from the totals and the deltas (`agent_hub.monitoring.read._SESSIONS_SQL`), instead of every visible session.
- Table: `session_open_delta` (V57, #2093, hub migration `20261222182519_session_active_order`)
  - Columns: `id` bigint identity PK, `wg_id`, `vm_id` text (`''`: none), `sessions` integer (the change of the number); index `session_open_delta_wg` (`wg_id`).
  - Inserted only by the trigger function `hub.session_open_delta` (owner's rights) after every statement that inserts, updates or deletes sessions (statement triggers `session_open_delta`, `session_open_delta_change`, `session_open_delta_delete` with their transition tables, enabled always).
  - Each statement inserts one row per workgroup and VM whose number it changes, none for an update that changes none of `ended_at`, `vm_id` and `wg_id`.
  - No writer updates or locks a shared row, so writers never wait for each other's counts (#2093 Review 1: an in-place counter made them wait and deadlock).
  - Writer gets `SELECT` only; the fold deletes the rows (retention by the job), no export carries them: a restore inserts the sessions and the trigger counts them again as delta rows.
- Table: `work_start` (WORK-START, hub migration `20261217193407_work_start_queue`, `contracts/changes/WORK-START.md`)
  - Columns: `seq` bigint identity PK (the order of the central queue), `session_id` FK `session`, `caller` FK `device` (the device that polls the ticket), `ticket` text CHECK 16 lowercase hex digits (chosen by the runner), `cpus` int CHECK 1..64, `kind` CHECK in (`work`,`ci`,`run`), `created_at`, `closed_at` NULL.
    `run`: a `test.run` the hub places (hub migration `20261219103000_run_placement`, ADR-1776).
    The kind `run` is taken only while the hub's switch `placed_test_runs` is on (`src/agent_hub/features.json`); while it is off the job `runplace.switched_off` closes every open ticket of that kind.
  - Column `operation_id` uuid NULL (hub migration `20261219103000_run_placement`): the test operation of a ticket of kind `run`, and only of such a ticket (CHECK `work_start_run_operation`, NOT VALID for the rows before it); partial index `work_start_operation` (`operation_id`) WHERE `operation_id` IS NOT NULL.
  - Column `memory_mib` int CHECK 1..1048576: derived by the hub from the device class and the cores.
  - Columns `expires_at` (the lease, 30 s after the last poll), `retry_at` (when the ticket is judged again: the time of its first poll, then 3 s after each decision) and `target` FK `device` NULL (set while granted).
  - Column `disk_mib` NULL: the disk of the size, derived like `memory_mib`; NULL on a ticket written before migration `20261218034512_work_start_reason` until its next poll.
  - Column `reason` NULL CHECK in (`turn`,`busy`,`disk`,`moving`,`refused`,`ineligible`): why the ticket has no grant at its latest judgement; NULL while granted or not judged yet.
    A grant, also the placement of a run, and a judgement that names another reason overwrite it; `work_start_history` keeps the old value (hub migration `20261222151509_work_start_history_reason`).
    `ineligible` (hub migration `20261219103000_run_placement`): no device of the workgroup may take the placed run now (keys, feature, version, a refusal within the hold).
  - Column `yield_pool` boolean NOT NULL DEFAULT false: the open grant orders the caller's ready agent pool VMs to give their disk (`grant_yield`), and a renewal answers the same order.
  - Column `granted_at` timestamptz NULL (hub migration `20261219213156_work_start_granted_at`, #1855): when the ticket was granted; a ticket judged again loses it (its old value kept in `row_history` since hub migration `20261222143700_work_start_history_granted_at`), a closed one keeps it.
    The hub counts the disk of every grant its device's last measurement does not hold (`agent_hub.scheduler.diskroom.reservations`, `contracts/changes/DISK-MEASURED.md`).
  - Column `room_elsewhere` boolean NULL (hub migration `20261222190010_work_start_room_elsewhere`, ML-18 of [runner-host-inventory.md](../runner-host-inventory.md)): whether another eligible device of the task had room for the start (size, room and disk) at a judgement that gave no grant; true once true, NULL before the first such judgement (`agent_hub.capacity.starts`, "Room elsewhere").
    The history trigger does not watch it: it only grows from NULL to false to true, so what it says (room elsewhere at some judgement or not yet) is never lost ([E-66](../KONZEPT.md#e-66)).
  - Column `rollout_at` timestamptz NULL (hub migration `20261226200500_work_start_rollout`, ADR-3021): the time the backstop counts from.
    That is the first judgement of the present wait for the disk, a move or an eligible device (`starts.counted`), or later the last answer without a grant while a release request held its caller closed; while the ticket waits for something else, the time of its last judgement or of the end of its work placement.
    A judgement without a grant writes it, and so does the answer to a request whose judgement is left to the hub's worker while the ticket's row is free (`agent_hub.capacity.later`).
    A moving mark of the running wait like `retry_at`, so the history trigger does not watch it.
  - Column `vault_items` uuid[] NULL (hub migration `20261228133052_work_start_vault_items`, ADR-1776 section 5): the IDs of the vault items a `test.run` named with the first poll of its ticket, sorted, never a value; NULL without items, on another kind and on a ticket whose runner did not name them.
    Written once with the ticket and never changed; it decides where the run may be placed and which items its target may open (`agent_hub.runplace.store.opens_item`).
  - Column `held` jsonb NULL (hub migration `20261229040702_work_start_refusals`): `at`, `reason`, `disk`, `memory` and `cores` of the ticket's last judgement without a grant, the figures of `held_back` (`agent_hub.capacity.held.kept`), written by the statement that writes `reason`.
    A grant, a placement and a refusal by a device set it NULL with the reason they write.
    A held move that writes `moving` without a judgement, and an end that only tells the last judgement, keep the figures while `reason` stays the same and set them NULL otherwise, so figures never stand beside another reason; the close of a waiting ticket keeps both.
    NULL also on a ticket judged by an older hub; a reader takes the figures only while their `reason` is the ticket's (`agent_hub.analysis.starts`).
    The history trigger does not watch it: it moves with every judgement, every 3 s, and only the figures of the last one are asked for; the device's own figures over time are in the metric series.
  - Columns `wg_id` and `task_id` uuid NOT NULL (the same migration): the workgroup and the task of the session, set by the trigger `work_start_wg` before every insert, so no writer names them; a session never changes either.
  - Column `page_key` uuid NOT NULL (the same migration): random, set by its default; it orders the starts of one moment and stands in the cursor of `view=refused_starts`, because `seq` counts the starts of every organization.
  - Partial index `work_start_wg` (`wg_id`, `created_at` DESC, `page_key` DESC) WHERE `granted_at` NULL AND `kind` in (`work`,`run`): the starts without a grant of a workgroup, newest first (03-api.md §6.1, `view=refused_starts`).
  - Partial index `work_start_granted_at` (`caller`,`granted_at`) WHERE `granted_at` IS NOT NULL: a device's grants since a time, by one probe (built concurrently, hub migration `20261219213157_work_start_granted_at_index`, ADR-1191).
  - Partial index `work_start_waiting_caller` (`caller`,`created_at`) WHERE `closed_at` NULL AND `target` NULL: the device monitoring's count (WORK-DISK).
  - CHECK `target` NULL or (`closed_at` NULL and (`target` = `caller` or `kind` <> `ci`)): a grant is never on a closed ticket, and on another device than its caller only for a start placed there: a test run of kind `run` (hub migration `20261219103000_run_placement`) or a work VM of kind `work` (hub migration `20261222222426_work_placement`, ML-18); the kind `ci` stays on its caller.
    The check of `20261222222426_work_placement` is added NOT VALID: it only widens the one before it.
    A placed work VM's ticket names its target but sets no `granted_at`, like a placed run's: its disk counts on the target through its live placement (`diskroom.RESERVED_SQL`), never on its caller.
  - CHECK `reason` in (`turn`,`busy`,`disk`,`moving`,`refused`,`ineligible`); `ineligible` (hub migration `20261219103000_run_placement`): no device of the workgroup may take the placed run, or the placed work VM of ML-18, now.
  - UNIQUE (`session_id`,`ticket`,`caller`,`kind`).
  - Partial indexes `work_start_waiting` (`seq`) WHERE `closed_at` NULL AND `target` NULL (the waiting tickets in their order) and `work_start_granted` (`target`,`expires_at`) WHERE `closed_at` NULL AND `target` NOT NULL (the open grants of a device, which count in its occupancy and bookings).
  - Writer gets `SELECT, INSERT, UPDATE` and USAGE on the sequence `work_start_seq_seq`, no DELETE ([E-66](../KONZEPT.md#e-66)): a closed or lapsed ticket stays as a row.
  - History trigger `work_start_history` (hub migrations `20261218024906_work_start_history` and `20261222143700_work_start_history_granted_at`): a changed grant or close keeps the old `target`, `closed_at` and `granted_at` in `row_history`, selected by the session.
    Since hub migration `20261222151509_work_start_history_reason` it also keeps the old `reason` and `memory_mib` that a grant, a placement or a new judgement overwrites.
  - The trigger fires only when `target`, `closed_at`, `granted_at`, `reason` or `memory_mib` changes (`WHEN` condition), so a poll that only renews the lease or moves the retry time, and a judgement that names the same reason again, call no trigger function; `granted_at` changes only together with `target`, so watching it fires on no further update.
  - Export: the rows go with the session's org (`agent_hub.backup.tables`, `SESSION_ROWS`).
  - Notes: written only by `POST /v1/device/work-start` (`agent_hub.capacity.starts.dispatch`, 03-api.md §6.1, 13-work-vm.md §2) and, for every ticket that is to be judged or whose request met a held row, by the hub's worker right after that answer (`agent_hub.capacity.later`, ML-19).
    That worker judges and closes tickets and never creates one.
    A `poll` creates the ticket or renews its lease, a `refuse` gives a grant back, a `close` (or a session that ended, or a closed task) sets `closed_at`; a lease that lapsed without a close is taken up again by the next poll without its old grant.
- Table: `run_placement` (rule E-92, ADR-1776, hub migration `20261219103000_run_placement`)
  - Switch: an attempt is placed only while the hub's switch `placed_test_runs` is on (`src/agent_hub/features.json`).
  - Columns: `id` uuid PK, `work_start` bigint FK `work_start`, `operation_id` uuid, `session_id` FK `session`, `task_id` FK `task`, `source` FK `device` (the session's device), `target` FK `device` (the device the attempt runs on, also the source itself), `cpus` int CHECK 1..64, `memory_mib` int CHECK 1..1048576, `disk_mib` int CHECK 1..104857600.
  - Column `state` CHECK in (`placed`,`accepted`,`running`,`ended`,`refused`,`lost`,`cancelled`), `reason` NULL (a code, CHECK `^[a-z][a-z0-9_]{0,63}$`), `outcome` NULL CHECK in (`passed`,`failed`,`error`,`timed_out`,`cancelled`).
  - Column `start_nonce` NULL CHECK 32 lowercase hex digits: the target's fresh value of its one start report, so a repeated report with the same value gets the same `go` (`agent_hub.runplace.store`); no secret, it authorizes nothing by itself.
  - Columns `created_at`, `expires_at` (the attempt's lease), `accepted_at`, `started_at`, `ended_at` NULL; CHECK (`state` live) = (`ended_at` NULL), CHECK `state` <> `running` or `started_at` NOT NULL, CHECK `start_nonce` NULL or `started_at` NOT NULL.
  - Unique partial indexes `run_placement_live` (`work_start`) and `run_placement_operation_live` (`operation_id`) WHERE `state` IN (`placed`,`accepted`,`running`), and `run_placement_operation_started` (`operation_id`) WHERE `started_at` IS NOT NULL: one live attempt per ticket and per operation, and at most one attempt of an operation that ever started.
  - Indexes `run_placement_target` (`target`,`expires_at`) and `run_placement_source` (`source`) WHERE the state is live, `run_placement_ticket` (`work_start`,`target`) and `run_placement_session` (`session_id`,`created_at`).
    Index `run_placement_session_target` (`session_id`,`target`) (hub migration `20261226000102_run_placement_session_target`, built concurrently): whether the hub placed a test run of a session on the device that pushes its samples (`agent_hub.outbox.handlers_metrics`).
  - Only metadata: the order, the workspace and the result pass between the two devices as ciphertext frames on their device sockets and are never stored by the hub ([E-67](../KONZEPT.md#e-67)).
  - Writer gets `SELECT, INSERT, UPDATE`, no DELETE ([E-66](../KONZEPT.md#e-66)): an ended attempt stays as a row.
  - History trigger `run_placement_history`: a change of `state` or `target` keeps their old values in `row_history`, selected by the session; a renewed lease calls no trigger function.
  - Notes: written by `agent_hub.capacity.starts._admit_run` (`agent_hub.runplace.store.place`) and the routes `POST /v1/device/run-placements/report` and `/cancel` (03-api.md).
    While the switch is off the job `runplace.switched_off` (`agent_hub.runplace.jobs`) ends every live attempt `cancelled` with the reason `switched_off` and closes its ticket: no device can report or cancel it then.
- Table: `work_placement` (ML-18 of [runner-host-inventory.md](../runner-host-inventory.md), second part, hub migration `20261222222426_work_placement`, `contracts/changes/ML-18-WORK-PLACED.md`)
  - Columns: `id` uuid PK, `work_start` bigint FK `work_start`, `session_id` FK `session`, `task_id` FK `task`, `source` and `target` FK `device` (the caller and the device that holds the VM), `cpus` 1-64, `memory_mib` and `disk_mib` > 0 (the size in the target's class).
  - Columns `state` CHECK in (`placed`,`accepted`,`running`,`stopped`,`ended`,`refused`,`lost`,`cancelled`), `reason` text NULL (lower-case word of at most 64 characters), `created_at`, `expires_at` (the target's lease), `accepted_at`, `started_at` (set before `running`, the first start) and `ended_at` (set exactly when the state is neither live nor `stopped`).
  - Column `missing_since` NULL (hub migration `20261227132217_work_placement_missing`): the time of the first report in a row of its source that did not name the running or stopped placement; NULL again once a report names it.
    The next such report, at least 45 seconds later, ends the placement `cancelled` with the reason `source_forgot` (`agent_hub.workplace.store.held`).
  - Columns `kept_until` and `resumed_at` NULL (hub migration `20261227192456_work_placement_stopped`): until when the target keeps the disk of a stopped VM, set at the stop and NULL again once the VM runs, and the time of the last resume, which names the attempt in orders, reports and requests and never repeats.
    `stopped` always has `kept_until`; a `placed` or `accepted` placement with it is a resume.
    A repeated stop of a `stopped` placement moves `resumed_at` on by one millisecond (from `created_at` before the first resume), so a resume delivered after it names an older attempt.
  - Column `scope` NULL CHECK in (`task`,`session`,`browser`,`run`) (hub migration `20261229121500_work_placement_scope`, `contracts/changes/ML-18-PLACED-VM-SCOPE.md`): what the VM is for, as the request that placed it named it; `run` is the test VM of one `test.run`, every other value an ordinary work VM, and NULL one whose request named no scope.
    Written once by the insert and named in the target's orders (`work_placements`, `scope`).
  - Partial UNIQUE index `work_placement_live` (`work_start`) WHERE the state is live or `stopped` (one such placement per ticket), index `work_placement_ticket` (`work_start`,`created_at`) and partial index `work_placement_target` (`target`,`created_at`) WHERE the state is live or `stopped` (`work_placements` of the desired state).
    Index `work_placement_session` (`session_id`,`target`) (hub migration `20261226000100_work_placement_session`, built concurrently): whether the hub placed a work VM of a session on the device that pushes its samples (`agent_hub.outbox.handlers_metrics`).
    Partial index `work_placement_given_up` (`target`,`ended_at`) WHERE the state is `cancelled`, the reason `stopped` and `started_at` is set (hub migration `20261231202800_placed_start_failures`, built concurrently): the VMs that started on a device and that their source gave up, for the start failures of the device (`agent_hub.scheduler.health.PLACED_SQL`).
  - Writer gets `SELECT, INSERT, UPDATE`, no DELETE ([E-66](../KONZEPT.md#e-66)): an ended placement stays as a row.
  - History trigger `work_placement_history`: every change of `state`, `missing_since`, `kept_until`, `resumed_at` or `reason` keeps the old value in `row_history`, selected by the session; a report that only renews the lease calls no trigger function.
  - Export: the rows go with the session's org (`agent_hub.backup.tables`, `SESSION_ROWS`).
  - Notes: a placement is made only while the switch `work_vm_anywhere` is on; one made then is settled after it went off (an unstarted one ends `cancelled` with the reason `withdrawn` at its ticket's next poll or close, `store.withdraw`).
    While the switch is off the job `workplace.switched_off` (`agent_hub.workplace.jobs`) ends every running or stopped placement, and an unstarted one whose source fell silent, `cancelled` with the reason `switched_off`: no session can call such a VM then.
    While it is on the job `workplace.kept` ends a stopped placement `cancelled` once `kept_until` passed (`keep_expired`), its session ended or its task closed.
    It also puts a resume back to `stopped` whose target fell silent (`device_lost`) or whose VM does not run 5 minutes after `resumed_at` (`start_timeout`).
    Written by `POST /v1/device/work-start` (the placement), `POST /v1/device/work-placements/report` and `POST /v1/device/work-placements/cancel` (`agent_hub.workplace.store`, 03-api.md §6.1); audited by the generic `request.write` and this history.
- Table: `launcher_order` (ML-03, hub migration `20261222201830_launcher_orders`, `contracts/changes/ML-03.md`)
  - Columns: `id` uuid PK (the order's ID and its idempotency key), `device_id` FK `device` (a platform device), `kind` CHECK in (`start`,`stop`,`delete`), `spec` jsonb object of at most 4,096 bytes (the order's parameters without the boot data).
  - Columns `state` CHECK in (`queued`,`done`,`failed`,`expired`), `created_at`, `expires_at` (the latest begin, after `created_at`) and `ended_at` NULL (set exactly when the state is not `queued`).
  - Column `boot` bytea NULL of at most 16,384 bytes: the boot data of a start with its single-use enrollment code ([ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) D-2020-9), only while the start is queued; cleared when the order ends, never kept by the history and never exported.
  - Columns `fault` text NULL (the closed fault of a `failed` order, set exactly then) and `tail` text NULL of at most 2,048 characters (the tail of `limactl`'s error, only with `failed`).
  - Partial indexes `launcher_order_queued` (`device_id`,`created_at`) WHERE `state` = `queued` (a device's open orders in their order) and `launcher_order_expiry` (`expires_at`) WHERE `state` = `queued` (the job `launcher.expire`).
  - Partial index `launcher_order_image_delete` (`device_id`,`spec ->> 'image_sha256'`,`ended_at`) WHERE `kind` = `delete` (hub migration `20261223114500_vm_images`, ML-05): whether a delete of an image a launcher report names ended after that report was both measured and received, one probe of the job `images.loop`.
  - Partial index `launcher_order_image_start` (`device_id`,`spec -> 'image' ->> 'sha256'`,`ended_at`) WHERE `kind` = `start` (the same migration): whether a start that names an image is queued or ended after that report, so the job deletes no image a start still needs (asked again under the device's queue lock), and a device's read lists no such image as retired until a later report.
  - Writer gets `SELECT, INSERT, UPDATE`, no DELETE ([E-66](../KONZEPT.md#e-66)): an ended order stays as a row.
  - History trigger `launcher_order_history`: an order's end keeps its old `state` in `row_history`, selected by the device; it fires only when `state` changes and never writes `boot`.
  - Export: the rows go with the device (`agent_hub.backup.tables`, `DEVICE_ROWS`), `boot` as NULL.
  - Notes: queued by `agent_hub.launcher.orders.enqueue` (no route; the producers come with ML-09 and ML-10), at most 32 queued per device; ended by `POST /v1/device/launcher/orders/{id}/result` (03-api.md §6.1) or by the job `launcher.expire` 900 s after `expires_at`; every step is audited `device.launcher_order`.
- Table: `launcher_report` (ML-03, hub migration `20261222201830_launcher_orders`)
  - Columns: `device_id` uuid PK FK `device`, `received_at`, `measured_at` (the device's clock), `version` text CHECK `N.N.N`, `uptime_s` bigint >= 0, `instances`, `images` and `running` jsonb arrays, `capacity` and `health` jsonb objects, `evidence` jsonb object NULL and `evidence_at` NULL (both or neither).
  - Writer gets `SELECT, INSERT, UPDATE`, no DELETE: the newest report of each device replaces the one before (one upsert per report).
  - History trigger `launcher_report_history`: a report that changes `version`, `instances`, `images` or `evidence` keeps their old values in `row_history`, selected by the device; it fires only for such a change, so the regular report calls no trigger function.
  - Export: the rows go with the device (`DEVICE_ROWS`).
  - Notes: written only by `POST /v1/device/launcher/report` (`agent_hub.launcher.reports`); a report without an evidence snapshot leaves the stored one (D-2020-17).
- Table: `guest_link` (ML-06, first and second part, hub migrations `20261223113814_guest_link`, `20261223194408_guest_link_vm_indexes` and `20261226120245_guest_link_session`, `contracts/changes/ML-06.md`)
  - Columns: `id` uuid PK (the link), `device_id` FK `device` (the platform device that started the VM), `vm_kind` CHECK in (`work`, `session`), `vm_id` text CHECK `wvm-<8 hex>` or `vm-<8 hex>` (a work VM's or a session VM's ID; that it fits the kind is checked by the hub's request model), `created_at`, `seen_at` (the newest of the creation, the enrollment and the last report).
  - A session VM's link is made only for the device whose `hub.vm` row holds that VM; the bound of 128 links in 10 minutes holds per kind.
  - Columns `enroll_hash` bytea of 32 bytes (the SHA-256 of the single-use enrollment code, never the code) and `enroll_expires_at` (after `created_at`; the code signs in only before it).
  - Columns `public_key` bytea of 32 bytes NULL and `enrolled_at` NULL, both or neither: the guest's own Ed25519 key, created in the VM ([ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) D-2020-9), and when it signed in.
  - Columns `seq` bigint >= 0 DEFAULT 0 (the newest report's number), `heard_at`, `uptime_s`, `jobs_running` (0 to 50) and `helper_ok` NULL, all set by the first report (and `seq` 0 exactly before it).
  - UNIQUE index `guest_link_enroll` (`enroll_hash`), index `guest_link_seen` (`device_id`,`seen_at`) (the recent links of a device) and index `guest_link_made` (`device_id`,`created_at`) (the links a device made lately, counted against the bound of 128 in 10 minutes).
  - Columns `ended_at` and `end_reason` NULL, both or neither (`deleted`: the device deleted the VM; `superseded`: a newer link of the VM signed in); a link older than 7 days counts as ended without a write.
  - Partial index `guest_link_vm_enrolled` (`device_id`,`vm_id`) WHERE `ended_at` IS NULL AND `enrolled_at` IS NOT NULL: the VM's one enrolled link that has not ended (migration `20261223194408_guest_link_vm_indexes`, which replaced the index `guest_link_vm` of every link that had not ended).
  - Partial index `guest_link_vm_pending` (`device_id`,`vm_id`,`enroll_expires_at`) WHERE `ended_at` IS NULL AND `enrolled_at` IS NULL: the VM's codes, read only while they may still sign in (migration `20261223194408_guest_link_vm_indexes`).
  - The end and the supersession write only those live links, so codes that lapsed unused are never read or written again, however many lapse over a VM's life.
  - Writer gets `SELECT, INSERT, UPDATE`, no DELETE ([E-66](../KONZEPT.md#e-66)): a link stays as a row, also after its end.
  - History trigger `guest_link_history`: the enrollment and the end keep their old values in `row_history`, selected by the device, never `enroll_hash`; a report calls no trigger function.
  - Export: the rows go with the device (`agent_hub.backup.tables`, `DEVICE_ROWS`).
  - Notes: written by `POST /v1/device/guest-links`, `.../end`, `POST /v1/guest/enroll` and `POST /v1/guest/health` and read by `GET /v1/device/guest-links` (`agent_hub.guestlink.store`, 03-api.md §6.1), only while the switch `guest_hub_link` is on; audited by the generic `request.write`.
    No content of a VM is stored ([E-67](../KONZEPT.md#e-67)): the report's figures only.
- Table: `vm_image_build` (ML-05, hub migration `20261223114500_vm_images`, `contracts/changes/ML-05.md`)
  - Columns: `id` uuid PK, `kind` (`golden`, `work`), `source_commit` text (40 hex), `task_id` uuid (the fixed task the build VM is billed to, no foreign key), `cpus`, `timeout_seconds` (60 to 21,600) and `max_bytes` (1 MiB to 64 GiB).
    Then `state` (`waiting`, `placed`, `started`, `built`, `published`, `failed`, `superseded`), `reason` NULL (for example `unmeasured_disk` on a waiting build that only devices without measured disk figures could take), `device_id` and `executor_id` NULL (no foreign key) and `placements` (0 to 4).
    Then `sha256` and `size_bytes` NULL (both or neither, the size at most `max_bytes`), `created_at`, `placed_at` NULL and `ended_at` NULL (set exactly in the three end states), and `checked_at` NULL (the job's last try of a waiting build or check of a live one).
    Then `ordinal` (the build's place in the orders of its kind, one more than every earlier order of the kind, written under the kind's order lock; UNIQUE index `vm_image_build_ordinal` (`kind`,`ordinal` DESC)).
    Then `disk_mib` bigint NULL (positive, at most 2^53 - 1; the disk the placement promised the device for the build, counted with its reservations while `central_images` is on and the build is live: whole until it started, then until the device's measurement after its start holds it, however long that takes; whole while no complete measurement with `disk_measured_s` holds it).
    Then `started_at` NULL (when the device reported the build VM started, by `started` or a first `built`; NULL again once the build waits; never set on a waiting build).
    Then `memory_mib` bigint NULL (positive; the RAM the placement promised the device for the build, which every admission of RAM counts while `central_images` is on until the device reported the build VM started and then a heartbeat after that start).
    Every judgement of free CPU counts the build's `cpus` for the same time.
    Then `refused` uuid[] and `refused_at` timestamptz[], both NOT NULL DEFAULT empty, of the same length and at most 4 (one per placement): every device that answered `refused` to a placement of the build and the time of each refusal, appended at each refusal and never moved or cleared by a later try or placement.
    The placement leaves out every device whose refusal lies within the hold of a refusal (ADR-1774 section 1 point 4), as the central builds leave out every device that refused within it.
  - Partial index `vm_image_build_waiting` (`checked_at` NULLS FIRST,`created_at`,`id`) WHERE the state is `waiting`, partial index `vm_image_build_kind_waiting` (`kind`,`id`) WHERE the state is `waiting` (the order's claim of a kind's waiting builds without a wait), partial index `vm_image_build_live` (`checked_at` NULLS FIRST,`id`) WHERE the state is live.
  - Partial indexes `vm_image_build_device` (also the placement's admission and, while `central_images` is on, the occupancy's count, ADR-1452) and `vm_image_build_executor` WHERE the state is live.
  - A device holds as many live builds as its CPU, RAM and disk take ([ADR-2928](../adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md)); at most 256 live in the whole hub, as many as one read names.
  - Partial UNIQUE index `vm_image_build_commit` (`kind`,`source_commit`) WHERE the state is neither `failed` nor `superseded`, index `vm_image_build_newest` (`created_at` DESC,`id` DESC).
  - Writer gets `SELECT, INSERT, UPDATE`, no DELETE (E-66).
  - History trigger `vm_image_build_history`: a change of `state`, `reason`, `device_id`, `executor_id` or `sha256` keeps the old values in `row_history` (hub-wide).
  - Export: hub-wide (`ALL_ROWS`), like the central builds.
  - Notes: ordered by `POST /v1/platform/image-builds`, placed and sent back to wait by the job `images.loop`, reported by `POST /v1/device/image-builds/{id}/report` (`agent_hub.images.store`); no audit row of its own (the generic `request.write`).
- Table: `vm_image` (ML-05, hub migration `20261223114500_vm_images`)
  - Columns: `sha256` text PK (64 hex), `kind`, `size_bytes`, `build_id` uuid UNIQUE FK `vm_image_build`, `source_commit`, `executor_id` uuid (no foreign key), `ordinal` (its build's: the images of a kind rank by the order of their builds), `published_at`, `retired_at` NULL.
  - Partial index `vm_image_current` (`kind`,`ordinal` DESC) WHERE `retired_at` IS NULL, partial index `vm_image_retired` (`retired_at` DESC,`sha256` DESC) WHERE `retired_at` IS NOT NULL, index `vm_image_newest` (`published_at` DESC,`sha256` DESC).
  - Writer gets `SELECT, INSERT, UPDATE`, no DELETE (E-66); history trigger `vm_image_history` keeps a change of `retired_at`.
  - Export: hub-wide (`ALL_ROWS`).
  - Notes: one row per published image; the image itself lies with the central executor that keeps it, never in the hub's database (ADR-2020 D-2020-8).
    A publication and the job `images.loop` retire all but the two newest of a kind by the order of their builds, under the kind's lock, so a kind has at most two rows with `retired_at` NULL at every commit, and `retired_at` is never before `published_at`.
- Table: `vm_image_executor` (ML-05, hub migration `20261223114500_vm_images`)
  - Columns: `executor_id` uuid PK (no foreign key), `verified_at` timestamptz.
  - Index `vm_image_executor_verified` (`verified_at` DESC,`executor_id`).
  - Writer gets `SELECT, INSERT, UPDATE, DELETE`: each pass of `images.loop` replaces the rows with the executors it verified (a valid central certificate, the feature announced), at most `EXECUTORS_MAX` (32), and deletes the others (history class 3c, derived).
  - Export: hub-wide (`ALL_ROWS`).
  - Notes: the requests of the images read a row verified within `FRESH_S` (90 s) instead of verifying a certificate or the platform log themselves (ADR-1191).
- Table: `attention_org_total` ([KONZEPT E-101](../KONZEPT.md#e-101), hub migration `20270102011540_attention_org_total`)
  - Columns: (`person_id`,`of`,`org_id`) PK, `of` text (a situation of `agent_hub.attention.derive.SITUATIONS`, or `open` for all open tasks), `tasks` integer (also 0), `others` integer; index (`org_id`)
  - Notes: how many tasks of a situation the person may read in an organization, and how many of the person's other organizations have some: what `GET /v1/me/attention/organizations` answers (`agent_hub.attention.organizations`).
    The job `attention.organizations` counts the marked organizations, one process at a time, and the transaction of the count sends the frame `attention_orgs` to the persons whose numbers or rights moved, so none is lost when the process stops right after the commit; its pass every 60 s is only the safety net.
    History class `3c`, not exported.
- Table: `attention_org_due` (same migration)
  - Columns: `id` bigint identity PK, `person_id` uuid NULL, `org_id` uuid NULL (both NULL: everybody), `closed_wg` uuid NULL (the workgroup whose closed tasks moved, so the numbers of `attention_org_done` its readers have, only with `org_id`); index (`person_id`) WHERE `org_id` IS NULL; the writer may read and delete
  - Notes: a mark per change that moves such a number, inserted in the change's own transaction by the triggers `<table>_attention_org*` of `org_member` and `wg_access` (the person) and `task_attention_org*` (the organization), enabled always, so also in a restore.
    The triggers of a membership, of an access and of a deleted record also wake the job with that commit; a written record wakes it by the signal `attention.moved` after the commit.
    The job removes the marks it read in the transaction of its count; a change that commits meanwhile keeps its own.
    While a mark of a person or of everybody stands, the person's request for an open situation answers no stored row and the total NULL, read in the statement of the rows.
- Table: `attention_org_day` ([KONZEPT E-101](../KONZEPT.md#e-101), hub migration `20270102100020_attention_org_done`)
  - Columns: (`person_id`,`since`) PK, `asked_at` timestamptz, `counted` boolean; indexes (`since`) and (`asked_at`) WHERE NOT `counted`
  - Notes: the starts of "Finished today" a person's browsers named, each at a local midnight.
    The first request with a start stores it and wakes the job with its commit, and answers no row and the total NULL; the job counts the start, sets `counted` and tells the person.
    The job removes a start older than two days and keeps at most the eight newest of a person.
    History class `3c`, not exported.
- Table: `attention_org_done` (same migration)
  - Columns: (`person_id`,`since`,`org_id`) PK, `tasks` integer (also 0), `others` integer; (`person_id`,`since`) → `attention_org_day` ON DELETE CASCADE
  - Notes: what `attention_org_total` holds of the open tasks, for the tasks closed since a start of the day: `of=done` of `GET /v1/me/attention/organizations`.
    The job `attention.organizations` counts the starts of a person again after a change of the person's rights, and those of the readers of a workgroup after a change of its closed tasks.
    History class `3c`, not exported.
- Table: `attention_org_done_due` (same migration)
  - Columns: `id` bigint identity PK, `person_id` uuid NULL, `org_id` uuid NULL (both NULL: everybody), `closed_wg` uuid NULL (the workgroup whose closed tasks moved, exactly with `org_id`); index (`person_id`) WHERE `org_id` IS NULL; the writer may read and delete
  - Notes: the marks of `attention_org_done`, so that hub code before this migration, which removes the marks of `attention_org_due` during a rollout, removes none of them.
    The trigger `attention_org_due_done`, enabled always, copies each mark of `attention_org_due` without an organization or with `closed_wg` in the transaction that leaves it; the migration copies those that stand already.
    The trigger `task_attention_org_since` marks a closed task whose `since` alone changes and wakes the job with that commit.
    While a mark of a person or of everybody stands here, the person's request with `of=done` answers no stored row and the total NULL; the marks of `attention_org_due` hold back the open situations.
    History class `3c`, not exported.
- Table: `task_attention` [P]
  - Columns: `task_id` PK, `org_id`, `wg_id`, `owner_id`, `category` CHECK in (`needs_decision`,`blocked`,`working`,`pending`,`unknown`,`done`), `reason` (code), `ref_kind` CHECK in (`operation`,`session`) NULL, `ref_id` NULL, `since`, `seq` ≥ 1, `subagents_total`, `subagents_active` (subagent sessions that work, ADR-4759), `updated_at`; CHECK (`ref_kind` NULL) = (`ref_id` NULL);
    indexes (`org_id`,`category`,`since` DESC,`task_id` DESC), (`wg_id`,`category`,`since`), (`owner_id`,`category`,`wg_id`); `event` gets the partial index (`task_id`,`received_at` DESC) WHERE `kind` = `prompt`
  - Column `asked_since` NULL (ADR-076 addendum 2026-12-14, hub migration `20261214195512_open_questions`): the time of that migration for every record that existed then, null for a later one; rule 3a takes no question asked before it except the one the record shows.
  - Partial indexes of that migration: `operation_task_asked` on `operation` (`task_id`,`created_at` DESC,`id` DESC) WHERE `state` = `succeeded` AND `type` IN (`human.approval`,`human.question`), and `session_transition_typed` on `session_transition` (`session_id`,`received_at`) WHERE `state` = `working` AND `reason` = `typed_prompt`.
  - Partial indexes of hub migration `20261222232441_attention_inputs_open` (ADR-1191, built concurrently): `pr_link_task_open` on `pr_link` (`task_id`,`created_at`) WHERE `session_id` IS NOT NULL AND `outcome` IS NULL, and `operation_task_running` on `operation` (`task_id`,`created_at` DESC,`id` DESC) WHERE `state` IN (`accepted`,`executing`).
    The refresh asks for one row of each in that order, so neither lookup scans the table however few tasks hold most rows.
  - Partial index of hub migration `20270101131500_pr_link_task_kept` (ADR-1191, built concurrently): `pr_link_task_kept` on `pr_link` (`task_id`,`created_at`) WHERE `outcome` IS DISTINCT FROM `closed`, for the same refresh's question whether a task with a missing draft has a link that is not closed (ADR-4681).
  - Partial index of hub migration `20261230123107_review1_implementer` (ADR-4487, built concurrently): `operation_task_pushed` on `operation` (`task_id`,`COALESCE(finished_at, created_at)` DESC,`id` DESC) WHERE `type` = `github.push` AND `state` IN (`accepted`,`executing`,`succeeded`).
    The newest push of a task tells the agent program of a Review 1 that names no pull request.
  - Index `task_attention_org_reason` (`org_id`,`category`,`reason`,`task_id`) INCLUDE (`wg_id`) (ADR-1191, #3288, built concurrently, hub migration `20261227150300_task_attention_org_reason`): what the filters of `GET /v1/orgs/{org}/tasks` read of an organization's records.
    The extended statistics `task_attention_category_reason` (`category`,`reason`; hub migration `20261227150400_task_list_statistics`) name the category a reason belongs to.
  - Partial index `task_attention_step` (`ref_id`,`since`,`task_id`) WHERE `reason` = `assigned` (ADR-2911, hub migration `20261226140000_open_steps`): the open steps of a person across organizations, read by `GET /v1/me/open-steps`.
    The migration also removes the records of open requests derived otherwise before, which `attention.backfill` derives again.
  - Column `need` text NULL (ADR-2911 decision 5, hub migration `20261227063500_open_steps_need_and_age`): on the record of an open step what the agent on it waits for (`credit_empty`, `device_missing`, `quota_choice`), which is not served, only the notices read it.
    On a `blocked` record of a failed task it is `pulls_unfinished` while the hub's wakes for its open pull request are used up (ADR-1517 section 10), served as the field `pulls_unfinished`; null otherwise.
    The migration also sets `since` of every open step to the time its task was captured; a record derived again and a step opened again after it was closed take that time as well.
  - Columns `hub_next` text NULL, `stands_since`, `cause_since` and `standstill_since` NULL (ADR-4783, hub migration `20261231121500_task_standstill`), written with the record and all null for a closed task but the last.
    `hub_next` is what the hub does next with the task (`agent_hub.attention.derive.HUB_NEXT`), and `stands_since` since when nothing of it has worked, null while something works or nobody can tell whether a test runs.
    `cause_since` is since when the reason has said why it stands, or has not, and `standstill_since` the `cause_since` the job `attention.standstill` counted last; neither is served.
  - Partial index of that migration: `task_attention_standing` (`cause_since`,`task_id`) WHERE `cause_since` IS NOT NULL, the records that job searches.
  - Partial indexes of hub migration `20261231121501_task_standstill_indexes` (built concurrently): `task_attention_open` on `task_attention` (`task_id`) WHERE `reason` <> `closed`, and `pr_link_task_ended` on `pr_link` (`task_id`,`outcome_seen_at`) WHERE `session_id` IS NOT NULL AND `outcome` IS NOT NULL.
  - An open record written before the migration has no `hub_next`; that job derives it once, and until then the hub serves `unknown`.
    The job also derives a record again whose `hub_next` contradicts its category or reason, which a hub of the release before leaves behind during a rolling start.
  - Notes: projection, ADR-076 (KOR-39); derived from task, session and operation metadata; written by `agent_hub.attention.store.refresh`, and by `agent_hub.attention.store.announce`, which only raises `updated_at` and resends the record after a change of the task's chosen device (contracts/changes/ATTENTION-STATE.md); exported with the org
  - Column `count_xid` bigint NULL (ADR-108 section 1b, #2196, hub migration `20261223094944_task_counts_kept`): the transaction that last inserted the record or changed its `category`, `reason` or `since`, set by the trigger `task_attention_count_mark` before the row is written; the trigger `task_attention_count_unmark` marks the task of a deleted record.
    The partial index `task_attention_count_xid` (`count_xid`) WHERE `count_xid` IS NOT NULL (migration `20261223094946_task_counts_kept_index`, built concurrently) reads the records marked since the watermark of the kept counts.
    The partial index `task_attention_count_wg_xid` (`wg_id`, `count_xid + 0`) WHERE `count_xid` IS NOT NULL (migration `20261224093005_task_counts_wg_xid_index`, built concurrently) reads those of the workgroups a counter request reads.
- Table: `task_count` (ADR-108 section 1b, #2196, hub migration `20261223094944_task_counts_kept`)
  - Columns: (`wg_id`,`state`,`status`,`urgency`,`category`,`reason`) PK (`''` for a task without an attention record), `tasks` bigint ≥ 0: the tasks of the workgroup under that key.
  - Written only by the job `tasks.counts` (`agent_hub.tasks.kept`): a count is raised and lowered, a count that falls to zero stays a row with zero.
  - Notes: the counters (`agent_hub.tasks.read.count_tasks`) read it, corrected by the tasks marked since the watermark, for a workgroup that is `ready`; derived, no export carries it.
- Table: `task_count_closed` (the same migration)
  - Columns: (`wg_id`,`slot`,`state`,`status`,`urgency`) PK, `tasks` bigint ≥ 0: the closed tasks (`done/closed`) of the workgroup per quarter hour of UTC (`slot`) in which their record entered `done/closed`, the counts of `done_today`.
  - Written only by the job `tasks.counts`; derived, no export carries it.
- Table: `task_count_key` (the same migration)
  - Columns: `task_id` PK, `wg_id`, `generation`, `state`, `status`, `urgency`, `category`, `reason`, `slot` NULL: the key and quarter hour the job last counted the task under, in that generation of its workgroup's counts.
    And `owner_id`, `assignee_id`, `topic_id` NULL (migration `20261223162335_task_counts_by`): the owner, person and topic it was counted under.
  - Written only by the job `tasks.counts`; derived, no export carries it.
- Table: `task_count_by` (ADR-108 section 1b part 2, #2239, hub migration `20261223162335_task_counts_by`)
  - Columns: (`wg_id`,`dim`,`value`,`state`,`status`,`urgency`,`category`,`reason`) PK, `dim` CHECK in (`assignee`,`topic`,`owner`,`pair`,`subject`), `value` the ID as stored (`''` for no person or topic; `pair` `<owner>/<assignee>`), `tasks` bigint ≥ 0.
  - Written only by the job `tasks.counts`; the counters with one of `assignee`, `topic` and `mine=1`, and `people=1` alone, read it for a workgroup that is `ready`; derived, no export carries it.
- Table: `task_count_by_closed` (the same migration)
  - Columns: (`wg_id`,`dim`,`value`,`slot`,`state`,`status`,`urgency`) PK, `dim` CHECK in (`assignee`,`topic`,`owner`,`pair`), `tasks` bigint ≥ 0: the closed tasks per dimension, value and quarter hour of UTC of their close.
  - Written only by the job `tasks.counts`; derived, no export carries it.
- Table: `task_count_wg` (the same migration)
  - Columns: `wg_id` PK, `state` CHECK in (`building`,`ready`), `generation` ≥ 1, `cursor_at`/`cursor_id` NULL (the backfill's place in the order of `task_wg`; both or neither, CHECK `task_count_wg_cursor`), `since_xmin` NULL, `built` ≥ 0, `started_at`, `ready_at`, `checked_at` NULL, `drifts` ≥ 0, `drift_at` NULL.
    And `catch_xmin`, `catch_cursor` NULL (migration `20261223162335_task_counts_by`): the round of the catch-up that folds the tasks marked during the backfill in steps of at most `FOLD_BATCH`.
    And `zero_cursor` text[] NULL (the place of the steps that set the kept rows of a new generation to zero, at most `ZERO_PAGE` rows each) and `by_generation` NULL (the generation this release's job set `ready`; the counts per person and topic are read only where it equals `generation`), Review 1 of #2239, the same migration.
    And `catch_rounds` integer ≥ 0, default 0 (the rounds of the catch-up of this generation that ended without the workgroup becoming `ready`; the backfill takes the building workgroup with the fewest first), Review 2 of #2239 at 609154f, the same migration.
    And `catch_xmax` bigint NULL (the upper mark a round of the catch-up fixes at its first step; every step of the round takes only the marks below it, so the round is a finite set), Review 2 of #2239 at b4948d6, the same migration.
    While the catch-up runs, `cursor_at`/`cursor_id` hold the cursor `COUNTED` (1970-01-01 UTC, the zero UUID): the previous release reads it as a backfill with nothing left to count.
  - The migration enters every workgroup as `building`, the job every later one; a drift found by the job's check starts the next generation.
  - Trigger `task_count_wg_writer` (`task_count_writer`, migration `20261223162335_task_counts_by`): an insert, or an update of `state`, `generation`, `cursor_at`, `cursor_id`, `since_xmin` or `built`, by a transaction that does not name this release's job (`agent_hub.task_counts` = `by`) sets `task_count_job.by_stale`.
  - Written only by the job `tasks.counts`; derived, no export carries it; `GET /v1/orgs/{org}/tasks/counts/status` reads it.
- Table: `task_count_job` (the same migration)
  - Columns: `id` PK CHECK = 1, `watermark` bigint (every task marked by a transaction below it is folded), `round_xmin` and `round_cursor` NULL (the round that runs), `rounds`, `step_at`, `attempts`, `failed_at`, `error` NULL (a class name, CHECK of its form).
    And `cluster` NULL (the system identifier of the cluster the watermark belongs to, `pg_control_system()`; another one starts the kept counts again).
    And `by_stale` boolean NOT NULL default false (migration `20261223162335_task_counts_by`): other code than this release's job wrote the state of the kept counts; while it is set the counts per person and topic are not read, and the job's next step starts every workgroup again and clears it.
    And `fold_run` integer ≥ 0, default 0 (the same migration, Review 2 of #2239 at 7204770): the fold steps since the backfill's last turn; at `FOLD_TURN`, and after a round of the fold ended, the next step is a backfill step while a workgroup is building.
    And `round_xmax` bigint NULL (the same migration, #2239): the upper mark of the running round of the fold, fixed by its first step; every step of the round takes only the marks below it, so the round is a finite set and ends while new tasks keep coming.
  - Trigger `task_count_job_writer` (`task_count_writer`): an insert, or an update of `watermark`, `round_xmin` or `round_cursor`, by a transaction that does not name this release's job sets `by_stale`.
  - The job enters the one row at its first pass; derived, no export carries it.
- Table: `session_transition` [AO]
  - Columns: (`session_id`,`seq`) PK, `state`, `reason`, `at` (device clock), `received_at`, `reported_by`, `ready_since` NULL, `ahead`
  - Notes: drives the countdown status list
    `ahead` (hub migration `20270101080500_session_transition_ahead`, false by default): the step of a start reached the hub ahead of its device's outbox (`agent_hub.outbox.ahead`, ADR-048), so its time says nothing of how far the device's reports run behind (`agent_hub.failover.watchdog.LAG_SQL`).
    `ready_since` (hub migration `20261227113700_session_transition_ready_since`): for a step that may have taken a prompt up (`working`, `resuming`), since when its session could have taken it, as the hub knew it at the step (`agent_hub.scheduler.delivery.READY_SINCE_SQL`).
    NULL for every other step and for every step stored before that migration.
    The partial index `session_transition_ready` (`received_at`) `WHERE ready_since IS NOT NULL` serves the read of the prompts taken up late (`delivery.TAKEN_SQL`; built concurrently, migration `20261227113701_session_transition_ready`).
    The partial indexes `session_transition_working` (`session_id`, `received_at`) `INCLUDE (reason)` `WHERE state = 'working'` and `session_transition_first` (`session_id`) `INCLUDE (reason)` `WHERE seq = 1` serve the prompt routing from the index alone (`agent_hub.sessions.prompts.MAIN_SESSIONS_SQL`; built concurrently, migration `20261214164819_routing_indexes`).
    The partial index `session_transition_idle` (`session_id`, `at`) `WHERE state = 'idle'` binds an early stop to the idle transition of its device time: at most two rows read, over all of the session's idle transitions (`agent_hub.earlystop.store._TURN_END`; built concurrently, hub migration `20261223213041_session_transition_idle`, #2335).
- Table: `session_access`
  - Columns: `session_id` PK (no FK), `seq` ≥ 1, `kind` NULL CHECK in (`subscription`,`api_key`,`platform`), `source` NULL CHECK in (`own`,`shared`,`file`), `key` NULL, `wait` jsonb NULL, `cause` jsonb, `applied` bool, `decided_at`, `placed_at` NULL (since when the session is on the subscription `key` names;
    a later order for the same subscription keeps it; NULL: `decided_at`);
    `crossed` bool, default false (the session was placed on `key` before the one walk of both programs and keeps exactly that subscription while it stays eligible, ADR-818 §2, hub migrations `20261227164741_session_access_crossed` and `20261228100237_session_access_crossed_held`);
    index `session_access_placed` (`key`, COALESCE(`placed_at`, `decided_at`)) WHERE `key` IS NOT NULL AND `applied` (rule E-87, hub migration `20261224094832_session_access_placed`, built concurrently; it replaced the index (`key`) of hub migration 20261210100509_access_decisions):
    the limits find the sessions of an access by it; the choice of a subscription ([KONZEPT E-73](../KONZEPT.md#e-73)) counts from the live sessions of `session_live` alone (`agent_hub.models.assigned.COUNT`), never from the orders of every session ever placed
  - Notes: the current model access order of a session, decided by the hub (ADR-818 §1, §5; `agent_hub.models.access`): `seq` grows with every new order, `kind` NULL means no access (`cause.reason` says why, and `cause.since` since when a subagent waits so, kept over the renewals of the order, ADR-4686), `key` is the record ID of a further subscription (`shared`), `wait` is `{until, dfx_choice}`;
    the source `file` with the key `operator:<label>` is only in orders from before 2026-12-27, and the hub decides again for a live session that still has one (ADR-538 §5a);
    `applied` once a runner carries the order out - only then it is a placement that later choices count (ADR-818 §4, §7); replaced by the newest order, never deleted (the grants hold no DELETE, E-66); every replaced order is kept in `row_history` by the trigger `session_access_history`, selected by its session (§2.10, hub migration `20261210163000_session_access_history`); exported with the org
  - Partial index `session_access_unserved` (`session_id`) WHERE `kind` IS NULL (rule E-87, hub migration `20261217172331_quota_push_indexes`): the orders without an access, which `agent_hub.models.limits._UNSERVED` reads on a quota push, not every order ever kept.
- Table: `access_observation`
  - Columns: `id` PK, `session_id`, `seq`, `org_id`, `device_id` (no FK), `access_key` NULL, `status` CHECK in (`401`,`403`,`429`,`402`,`model_not_in_plan`,`success`), `model` NULL, `effect`, `at`, `received_at`, `retry_after` integer NULL (the provider's `Retry-After` of a `429` in seconds, hub migration 20261210235036_retry_wait);
    `record_version` integer NULL CHECK >= 1 (the record version a `401`, `403` or `402` of a further subscription names, ADR-818 §6 amendment 2026-12-14, hub migration 20261214165218_observation_record_version);
    indexes (`access_key`,`at`) WHERE `access_key` IS NOT NULL, (`session_id`,`at`), (`org_id`,`received_at`) (hub migration 20261210100510_access_limits)
  - Notes: what the runners observed of the model accesses (ADR-818 §6, outbox item `access_observation`) and the successes that end a streak or the probation of a record (from `usage` items; `at` the request's time, `received_at` the hub's): `access_key` is the access the order `seq` stood for (the record ID of a further subscription, `own:<owner>`, `dfxkey:<device>`;
    `operator:<label>` for a token file in rows from before 2026-12-27, and an observation of one since then has the effect `none` and makes no limit;
    for a session whose task is pinned to a further program's family (`hub.task_combination`, ADR-1027) its own subscription is `own:<family>:<owner>`, for example `own:openai:<owner>`, and `own:<owner>` stays the first program's (`agent_hub.models.limits.own_key`, `ACCESS_KEY`);
    NULL: none), `effect` what the hub made of it (`deferred`, `counted`, `blocked`, `exhausted`, `refused_model`, `grace`, `late` (since 2026-12-31: a `429` that answers a request to the access the session ran on before), `limited`, `none`, `success`); append-only by its grants and never deleted (E-66); exported with the org
- Table: `access_limit`
  - Columns: `id` PK, `access_key`, `kind` CHECK in (`exhausted`,`blocked`,`deferred`,`refused_model`,`runner_refused`), `model` NULL (set exactly for `refused_model`), `identity` NULL (the record version or the record, Notes), `at`, `until` NULL, `ended_at` NULL, `org_id`, `session_id` NULL, `device_id` (no FK), `created_at`, `reason` NULL (for `runner_refused` the reason the runner gave,
    outbox item `access_refused`, hub migration 20261210100511_access_orders; for `exhausted` only `retry_after`, a mark from a provider's `Retry-After` of at most 8 days that a free reading taken at least 300 s after the refusal ends, hub migration 20261210235036_retry_wait),
    `ended_by` NULL (the newer fact that set `ended_at`: `reading`, `success` or `version`, hub migration 20261214163844_access_limit_ended_by); indexes (`access_key`,`at`), (`org_id`,`created_at`) (hub migration 20261210100510_access_limits)
  - Partial index `access_limit_open` (`access_key`) WHERE `ended_at` IS NULL AND `kind` <> `deferred` (rule E-87, hub migration `20261215134311_session_live`): the limits that can still hold, which `agent_hub.models.limits._UNDECIDED` probes for each live session, not every limit ever kept under a key.
  - `session_id` is null only for an `exhausted` mark made from a limit an older runner reported of an own subscription (`quota_limit`), which no session observed (`limits.carry_reported`, hub migration `20261229033535_access_limit_without_session`).
  - Notes: the limits the hub keeps centrally (ADR-818 §6, `agent_hub.models.limits`): a limit holds from `at` until `until`, a new version of its record or `ended_at` (set by a newer reading, or for the block of a record by an answered request after it);
    an `exhausted` mark of an own subscription also ends by a new version of it that is no login of the same account (a device's renewal, an upload naming the account the current version's upload named, a write whose client says that the login stayed, `same_login`, a logout, or the rotation of the person's key),
    with `ended_at` set, never before the mark's `at`, and `ended_by` `version` (ADR-818 §6 amendment 2026-12-17);
    a `blocked` limit of a record carries in `identity` the version the observation named (`record_version`, ADR-818 §6 amendment 2026-12-14), else the record's version when the hub made the limit;
    a `blocked` limit under the key of an own subscription (`own:`) carries the ID of the record it was made for, NULL before 2027-01-01, and a move of the record keeps copies, already ended, of the blocks that prove its refusal under its new key (ADR-4686 section 3, `limits._follow`);
    a `runner_refused` limit (ADR-818 §5) is kept under the access the refused order named - also `apikey:<owner>` for an own API key and `platform:<device>` for the platform key of a platform device - and holds for 300 s on the device that refused only,
    also for the organization's record of a further program (`access.candidates`, ADR-1882 as amended on 2026-12-23);
    a `runner_refused` limit with the reason `model_not_served` holds for its `session_id` alone, because the device's catalog lacks that session's model and not the credential (`limits.refuses`, second review of #2229, L1; no column changes);
    for a session whose task is pinned to a further program's family (ADR-1027) the own API key is `apikey:<family>:<owner>` and the own subscription `own:<family>:<owner>`, apart from the first program's `apikey:<owner>` and `own:<owner>` (`limits.own_api_key`, `limits.own_key`, `LIMIT_KEY`);
    read by the decision of a session's access, "My subscriptions" and the model picker alike (`agent_hub.models.quotas.further_usage`, `own_release`); limits under a key `operator:<label>` are history from before 2026-12-27 and read by nothing; never deleted (the grants hold no DELETE, E-66); exported with the org
- Table: `access_decision`
  - Columns: `id` PK, (`session_id`,`seq`) UNIQUE, `org_id`, `device_id` (no FK), `trigger`, `kind` NULL, `source` NULL, `chosen` NULL, `wait` jsonb NULL, `reason` NULL, `candidates` jsonb (array), `applied` bool, `decided_at`; index (`org_id`,`decided_at`) (hub migration 20261210100509_access_decisions)
  - Notes: the log of every decision of a session's model access (ADR-818 §8): the trigger (`start`, `child`, and for a session that has an order:
    `observation`, `reading`, `refusal`, `runner`, `setting`, `consent`, `model`, `credential`, `release`, `timer`, `urgency` - `agent_hub.models.access`, ADR-818 §6), the chosen access and every candidate among the organization's subscriptions `{key, source, eligible, reason, free, measured_at, placements, rank, until}`,
    the chosen one also with `decided` (`free` or `sessions`: what put it first, said when the decision is made, `agent_hub.models.access.decided_by`; absent where neither did and in rows from before 2026-12-31); append-only by its grants (SELECT and INSERT only) and never deleted (E-66);
    partial index `access_decision_served` (`org_id`,`decided_at`) WHERE `wait` IS NULL AND `source` IN (`shared`,`file`) (hub migration `20261214221240_model_access_none`: the newest order of an organization on one of its subscriptions without a wait, `agent_hub.notifications.rules._SERVED`; decisions with the source `file` are from before 2026-12-27);
    exported with the org
    The `reason` `urgency_hold` names an order the urgency rule holds: it keeps the access the walk gave and waits until the hub's next look (ADR-1148 §4).
    The trigger `urgency` is the decision made again after the answer for the rule of the hold by urgency: after a change of a task's urgency, or for a hold that a decision inside a request would begin or end (ADR-1148 §4).
- Table: `urgency_hold`
  - Columns: `id` PK, `session_id`, `task_id`, `org_id` (no FK), `urgency` CHECK in (`low`,`normal`,`high`), `threshold` real (0 < x ≤ 100), `variant` CHECK in (`general`,`fable`,`openai`), `free_percent` real (0–100), `measured_at`, `held_at`,
    `released_at` NULL (≥ `held_at`), `release_cause` NULL CHECK in (`figure`,`urgency`,`no_figure`,`switch_off`,`access`,`quota_wait`,`ended`,`open_pull`), `release_percent` real NULL (0–100);
    CHECK `released_at` and `release_cause` both NULL or both set, `release_percent` only with `released_at`;
    UNIQUE index `urgency_hold_open` (`session_id`) WHERE `released_at` IS NULL; indexes `urgency_hold_org` (`org_id`) WHERE `released_at` IS NULL, `urgency_hold_task` (`task_id`,`held_at`); grants SELECT, INSERT, UPDATE (hub migration `20261214121724_urgency_hold`; the cause `open_pull` since `20261219185000_open_pull_counts`, the variant `openai` since `20261227165416_urgency_second_program`)
  - Notes: the holds of main sessions by the urgency rule ([ADR-1148](../adr/1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md) §6; `agent_hub.urgency.store`):
    `urgency` and `threshold` are those the session was held at (a later raise that leaves the hold does not change them; they never decide the release, the task's current urgency does), `variant`, `free_percent` and `measured_at` those of the figure at the hold;
    `release_cause` `figure` is the figure at the current threshold after the minimum hold, `urgency` a raise whose threshold the figure reaches in the decision made for that change, or a task that is `urgent` (ADR-1148 §3), `open_pull` a task that works on an open pull request waiting for no person while `open_pull_guard` is on (ADR-1517 §6, it carries the figure);
    `release_percent` is the figure at its end (NULL where the hub read none: `no_figure`, `switch_off`, `access`, `quota_wait`, `urgency` of a task that is `urgent`, `ended`);
    written and ended in the transaction that records the session's order (`agent_hub.models.access.decide`), ended with `ended` by the job `urgency.sweep` for a session that ended, and with `switch_off` by the same job for a live session while the switch `urgency_quota_pause` is off (the job then decides that session's access again), the job one task per short transaction of its own;
    every end is one `UPDATE ... WHERE released_at IS NULL RETURNING`, and only a row the writer really ended is audited (`session.urgency_released`) and counted; the writer may select, insert and set the end of a row, never delete (E-66); exported with the org
    A row is written and ended only by a decision after every answer - the notification worker, the periodic access review or the job `urgency.sweep` (ADR-1148 §4 point 4) -, never inside a request or a device call.
    `org_id` is the session's own organization, also for a session of an admin's private organization that the figure of an organization its owner is an active admin of holds (ADR-1907 §8, while the switch `admin_private_accesses` is on): only the judging figure is that organization's; the row, its readers and its export are the private organization's.
- Table: `urgency_figure`
  - Columns: (`org_id`,`variant`) PK, `org_id` (no FK), `variant` CHECK in (`general`,`fable`,`openai`: the subscriptions of the second agent program), `free_percent` real NULL (0–100), `measured_at` NULL, `computed_at`;
    CHECK `free_percent` and `measured_at` both NULL or both set; grants SELECT, INSERT, UPDATE (hub migration `20261215092422_urgency_figure`; the variant `openai` since `20261227165416_urgency_second_program`)
  - Notes: the figure of an organization per variant as the hub last computed it for the holds by urgency ([ADR-1148](../adr/1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md) §6 point 5; `agent_hub.urgency.store.keep_figures`):
    `free_percent` and `measured_at` are the figure and the time of its oldest reading (both NULL: the organization has no figure), `computed_at` the time the hub computed it;
    written only by the job `urgency.sweep`, every 60 s while the switch is on: it computes every variant of every organization with a live main session on its subscriptions or an open hold of a live session without a lock, then stores them in one upsert in a transaction of its own;
    a computation older than the stored one changes nothing; a decision never writes it (a row shared across tasks, written in the decision's transaction, would deadlock with the lock of the audit chain);
    the decisions of the urgency rule (`agent_hub.urgency.rule.Kept`), `GET /v1/tasks/{task}` and `GET /v1/me/subscriptions/summary` read it and compute no figure (ADR-1191 §4), so a figure is at most about a minute old; a row computed five minutes ago or earlier (`rule.STALE`) is no figure for any of them;
    the writer may select, insert and overwrite a row with a newer computation, never delete (E-66); exported with the org
    While the switch `admin_private_accesses` is on, the job also computes the figures of every organization an admin's private organization among those organizations is served for, by whose figure such a session is judged (ADR-1907).
- Table: `session_release` [AO]
  - Columns: (`session_id`,`seq`) PK, `kind` CHECK in (`requested`,`answered`,`cut`,`closed`), `at` (hub time of the change), `requested_at`, `target` NULL, `cut`, `event_id` NULL (CHECK `cut` = (`event_id` NOT NULL)), `need_mib` ≥ 0, `outcome` CHECK in (`releasing`,`cutting`,`busy`) NULL, `closed_at` NULL; no foreign key, the writer may only add rows (hub migration `0103_task_move_marks`)
  - Notes: ADR-631, KONZEPT E-66: the release mark of a main session (`session.release_*`, below) after each change - a request, the device's answer, its cut with the turn's prompt, the clearing of the mark - kept for good, so the next request, which replaces the columns, loses nothing (`agent_hub.sessions.prompts.release_history`); exported with the org
- Table: `task_mode`
  - Columns: (`task_id` FK `task`,`mode`) PK, `version`, `state` CHECK in (`on`,`off`), `chosen_by`, `way` CHECK in (`web`,`tool`,`sentence`,`inherited`,`hub`), `op_id` NULL (always set for `sentence`), `origin_task` NULL (set exactly for `inherited`), `changed_at`, `changed_by` NULL (the hub), `reason` CHECK in (`person`,`session`,`chooser_left`,`hub_leads_off`) NULL, `driver_state` jsonb NULL,
    `settings_sealed` jsonb NULL; index (`chosen_by`) WHERE `state` = `on` (hub migration 0057, KOR-75);
    `wg_id` uuid NOT NULL, the workgroup of the task, set by the trigger `task_mode_wg` before every insert, and the index `task_mode_monitor` (`wg_id`, `changed_at` DESC, `task_id` DESC) WHERE `mode` = `monitor` and `state` = `on` (both hub migration `20261227070500_task_mode_wg`, ADR-1191)
  - Notes: working modes of a task (ADR-098 §3, [18-working-modes.md](18-working-modes.md)); written only by `agent_hub.modes.store` through the ways of ADR-098 §3, never by a migration or by default; exported with the org
- Table: `monitor`
  - Columns: `task_id` PK, `org_id`, `wg_id`, `state` CHECK in (`running`,`degraded`,`stale`,`paused`), `reason` NULL CHECK in (`person`,`wake_cap`,`cost_cap`,`error`,`timeout`) (set exactly for `paused` and `degraded`), `interval_s` (60–86400), `wakes_per_hour` (1–60), `daily_cost_cap_micro_usd`, `check_version` NULL, `last_started_at`, `last_ok_at`, `last_reported_at`, `last_hit_at`,
    `last_error_code`, `paused_by` NULL, `cap_since` NULL, `cost_day` NULL, `cost_base_micro_usd` NULL, `state_at`, `created_at`, `updated_at`, `asked_at` NULL (when the agent of the owner's hosted orchestrator last prompted the task, `20261211195311_monitor_notice`), `asked_event` NULL (that prompt's event), `asked_session` NULL (the main session it went to),
    `asked_ended_at` NULL and `asked_end_reason` NULL CHECK in (`reported`,`session_ended`) (the end of the turn it started, reported by that session's device or closed by the sweep when that session ended; `20261212065926_monitor_turn_end`),
    `down_since` NULL, `down_restart` NULL CHECK in (`running`,`failed`) and `down_ok_at` NULL (the dead-man state the hub told the owner and the `last_ok_at` it knew then; CHECK `monitor_down_told`: the first two together, `down_ok_at` only with them; ADR-1495; `20261217171500_monitor_message`); index (`wg_id`, `updated_at` DESC, `task_id` DESC) (hub migration `20261211141501_monitor`)
  - Notes: the monitor of a task with the mode `monitor` (ADR-940 §9): written by `agent_hub.monitor.store` the first time a person changes it or the session publishes its check (a read writes nothing), kept when the mode goes off (the API then shows `off`); plaintext metadata only; exported with the org, like its check versions, runs, hits, wakes and tellings (`agent_hub.backup.tables`)
- Table: `monitor_check` [AO]
  - Columns: (`task_id`, `version`) PK, `sealed` (≤ 384 KiB), `sha256`, `size` (1–262144), `set_by_session`, `set_at`
  - Notes: every version of a monitor's check script with its key salt, sealed under the workgroup key by the guest (ADR-940 §2); the hub never opens it
- Table: `monitor_run`
  - Columns: `id` PK, `task_id`, `session_id`, `device_id`, `check_version`, `state` CHECK in (`ordered`,`ok`,`error`,`timeout`), `error_code` NULL, `timeout_s` (30–120), `ordered_at`, `started_at`, `ended_at`, `reported_at` NULL (set exactly when not `ordered`), `operations`, `hits` (0–50), `woke`, `result_sealed` NULL (≤ 1 MiB), `state_sealed` NULL (≤ 384 KiB);
    indexes (`task_id`, `ordered_at` DESC, `id` DESC), (`device_id`, `ordered_at`) WHERE `ordered`, (`task_id`, `ended_at` DESC) WHERE `ok`
  - Notes: every run the hub ordered (ADR-940 §3): the device's report or the sweep (`timeout`/`lost`) ends it once; the sealed result and state are the device's, never opened by the hub
- Table: `monitor_hit`
  - Columns: `id` PK, `task_id`, `digest` and `fingerprint` (b64u of 32 bytes), `severity` CHECK in (`info`,`warn`,`critical`), `state` CHECK in (`open`,`cleared`), `opened_run`, `changed_run` NULL, `cleared_run` NULL, `opened_at`, `changed_at` NULL, `cleared_at` NULL, `acked`, `muted_until` NULL, `told_at` NULL, `told_wake` NULL; unique (`task_id`, `digest`) WHERE `open`;
    indexes (`task_id`, `opened_at` DESC, `id` DESC), (`task_id`, `digest`, `opened_at` DESC, `id` DESC) INCLUDE (`muted_until`) for the newest row of a reported digest and (`task_id`) WHERE the session was not told of the hit in its current state (`20261226192000_monitor_hit_reads`)
  - Notes: the hits of a monitor by their digests (HMAC under the check's sealed salt, ADR-940 §4 and §5): opened, changed and cleared by runs; `told_at` is when a wake told the session of it (a quiet hit is told when written), `told_wake` that wake; a new opening of a digest is a new row
- Table: `monitor_wake`
  - Columns: `id` PK, `task_id`, `run_id` NULL, `kind` CHECK in (`hits`,`degraded`), `new_hits`, `changed_hits`, `cleared_hits`, `ordered_at`, `delivered_at` NULL, `delivered_by` NULL, `cancelled_at` NULL, `turn_session` NULL (the main session the wake was delivered to),
    `turn_ended_at` NULL and `turn_end_reason` NULL CHECK in (`reported`,`session_ended`) (the end of the turn the wake's prompt started, reported by that session's device or closed by the sweep when that session ended; `20261212065926_monitor_turn_end`); indexes (`task_id`, `ordered_at` DESC, `id` DESC), (`task_id`, `ordered_at`) WHERE neither delivered nor cancelled
  - Notes: every wake the hub ordered for a monitor's session (ADR-940 §4) and when which device delivered it, or when it was cancelled (the mode off, the task closed); counts the wake cap
- Table: `monitor_tell` [AO]
  - Columns: (`wake_id`, `hit_id`) PK, `task_id`, `before_at` NULL, `before_wake` NULL, `told_at`
  - Notes: every telling of a hit by a wake with the mark it replaced (ADR-940 §4): when wakes are cancelled, each of their hits gets back the newest mark no cancelled wake set (its last delivered or still valid telling, a quiet mark, or none)
- Table: `monitor_notice`
  - Columns: `id` PK, `task_id`, `owner_id`, `event` CHECK in (`degraded`,`stale`,`wake_cap`,`cost_cap`,`recovered`,`turn_end`), `ordered_at`, `delivered_at` NULL, `delivered_by` NULL; indexes (`owner_id`, `ordered_at`) WHERE undelivered, (`task_id`, `event`, `ordered_at` DESC)
  - Notes: every notice of a monitor to its owner's hosted orchestrator (ADR-940 §7, P3; `20261211195311_monitor_notice`): a brake, stale, recovered, or the end of a turn a wake or the orchestrator's own prompt started; when which device delivered it to the orchestrator's session; waits while the owner has no live orchestrator
- Table: `monitor_message`
  - Columns: `id` PK, `task_id` NULL (only a test message has none), `owner_id`, `channel` CHECK in (`orchestrator`,`session`), `event` CHECK in (`down`,`restart_failed`,`up`,`test`,`restart`), `text` (1–1024 characters),
    `session_id` NULL (set exactly for `session`), `ordered_at`, `outcome` NULL CHECK = `delivered`, `outcome_at` NULL, `outcome_by` NULL;
    indexes (`owner_id`, `ordered_at`, `id`) WHERE an open `orchestrator`, (`session_id`) WHERE an open `session`, (`task_id`, `ordered_at` DESC), unique (`owner_id`) WHERE an open `test` (hub migration `20261217171500_monitor_message`)
  - Notes: every message of a monitor's self-heal and dead-man alert (ADR-1495, `agent_hub.monitorops.messages`): the restart prompt of a session the hub placed after a failed one, and the messages the owner's hosted orchestrator passes on to the user word for word with its monitor notices (down, restart failed, up, and a person's test; never superseded);
    the hub's fixed text with the task's number and times only; the outcome set once by the device; never deleted; exported with the org (a test message, without a task, belongs to no organization's export)
- Table: `milestone`
  - Columns: `id` PK (UUIDv7 of the client, the `ref` of its sealed `milestone.profile`), `org_id`, `wg_id` NULL (an organization's milestone), `responsible_id`, `target_day` (1900–2999), `target_time` NULL (the end of the day), `target_zone`, `due_at`, `reached_at` NULL (set once, latched), `cancelled_at` NULL, `cancelled_by` NULL, `created_at`, `created_by`, `updated_at`, `updated_by`;
    indexes (`org_id`,`due_at`,`id`) WHERE neither reached nor cancelled, (`org_id`,`updated_at` DESC,`id` DESC) WHERE reached or cancelled (hub migration `20261212151830_milestones`),
    (`wg_id`,`updated_at` DESC,`id` DESC) WHERE reached or cancelled (hub migration `20261226103700_milestone_list_indexes`),
    (`org_id`,`updated_at` DESC,`id` DESC) WHERE reached or cancelled and `wg_id` IS NULL (hub migration `20261227075300_milestone_ended_org`)
  - Notes: a dated goal of an organization decided by pull requests and checklist items (ADR-1049 §1, `agent_hub.milestones`); the workgroup never changes; title and goal sealed; the grants hold no DELETE, an overwritten target, responsible person or end is kept in `row_history` (E-66); exported with the org
- Table: `milestone_pr`
  - Columns: `id` PK, `milestone_id` FK, `wg_id`, `epoch`, `tag` (a link row of `pr_link`, no FK: a person may remove that row, the milestone then shows it `missing`), `task_id`, `added_at`, `added_by`, `session_id` NULL, `ended_at` NULL, `ended_by` NULL; unique (`milestone_id`,`wg_id`,`epoch`,`tag`) WHERE live, index (`wg_id`,`epoch`,`tag`) WHERE live,
    index (`task_id`) WHERE live (hub migration `20261226103700_milestone_list_indexes`),
    `state` CHECK in (`merged`,`open`,`closed`,`missing`) (hub migration `20261226105659_milestone_pr_state`)
  - Notes: the pull requests of a milestone; unlinking ends a row.
    `state` is the state of ADR-1049 §3, kept by triggers on this table, `pr_link` and `pr_link_watch` in the transaction of every write of its inputs, so the list of the open milestones counts it without reading the link rows; an ended row keeps its last one.
    A trigger leaves a row another transaction holds as it is, marks it in `milestone_pr_check` and never waits for it.
    One write of a link corrects at most 100 rows; when more name the link, one mark stands for all of them (hub migration `20261227075200_milestone_link_bound`).
    The job `milestones.evaluate` corrects a live row of a milestone neither reached nor cancelled whose link rows say otherwise, 60 seconds and the length of a pass later at most;
    a row of a reached or cancelled milestone can differ only while it has a mark, and the list then reads the link rows of that pull request.
- Table: `milestone_pr_check` (hub migration `20261226105659_milestone_pr_state`)
  - Columns: `id` bigint identity PK, `milestone_id`, `link_id` (the row of `milestone_pr`, no FK, whose check could wait for that row), `marked_at`; index (`milestone_id`)
  - Notes: the rows of `milestone_pr` whose kept `state` can be wrong: one a trigger found held, and one just linked, which a writer that began before does not see.
    Inserted by the triggers only, never unique, so no writer waits for a mark.
    A mark with the nil UUID as `milestone_id` stands for every row of the link its `link_id` names; the pass of the job that corrected all of them removes it.
    Each pass of the job `milestones.evaluate` corrects the marked rows and removes their marks after 10 minutes; history class `3c`, not exported.
- Table: `milestone_task`
  - Columns: `id` PK, `milestone_id` FK, `task_id` FK `task`, `added_at`, `added_by`, `session_id` NULL, `ended_at` NULL, `ended_by` NULL; unique (`milestone_id`,`task_id`) WHERE live, index (`task_id`) WHERE live
  - Notes: the tasks of a milestone (they do not decide its state)
- Table: `milestone_item`
  - Columns: `id` PK (UUIDv7 of the client, the `ref` of its sealed `milestone.item`), `milestone_id` FK, `org_id`, `position`, `created_at`, `created_by`, `done_at` NULL, `done_by` NULL, `ended_at` NULL, `ended_by` NULL; index (`milestone_id`,`position`) WHERE live
  - Notes: the checklist items; a tick taken back clears `done_*` (kept), removing ends the row
- Table: `milestone_transition` [AO]
  - Columns: (`milestone_id`,`seq`) PK, `state` CHECK in (`open`,`at_risk`,`overdue`,`reached`,`cancelled`), `reasons` text[], `at`, `cause` CHECK in (`write`,`job`), `notified` NULL (the notification written for it)
  - Notes: every state the hub recorded for a milestone (ADR-1049 §4): one row per change of state, under the milestone's row lock
- Table: `milestone_operation` [AO]
  - Columns: `operation_id` PK, `milestone_id`, `link_id` NULL, `created` NULL, `state` NULL, `error` NULL CHECK in (`not_found`,`rights_denied`,`params_invalid`,`limit_exceeded`), `reason` NULL CHECK in (`pr_not_linked`,`milestone_ended`,`other_workgroup`), `at`; the link and its state or the error, never both
  - Notes: the answer of an accepted `milestone.link_pr` or `milestone.link_task` (ADR-1049 §8): a repeated registration answers it and never links again
- Table: `vm`
  - Columns: `id` text PK (`vm-<8 hex>`), `device_id`, `wg_id` NULL, `state` CHECK in (`pool`,`assigning`,`running`,`stopping`,`stopped`,`deleted`), `golden_version`, `cpus`, `memory_mib`, `disk_gib`, `created_at`, `state_at`, `upgrade` jsonb NULL, `replaced_by` NULL, `switch_requested_at` NULL, `switch_requested_by` NULL (hub migration 0035, KOR-70)
  - Column `upgrade_shown` jsonb NULL (hub migration `20261229181000_vm_upgrade_shown`, KONZEPT E-101): what the hub derives from `upgrade` for the pages, `status`, `without_state`, `holds_total`, `sessions_total` and `without_state_total` (`agent_hub.vmswitch.service.shown`); kept by the trigger `vm_upgrade_shown` for every writer, NULL without `upgrade`
  - Column `taken_at` timestamptz NULL (hub migration `20261220024000_vm_taken_at`, #1855): when the VM got its workgroup - its first report with one, or a session taking a pool VM - or left `stopped` again.
  - Partial index `vm_device_counted` (`device_id`, coalesce(`taken_at`,`created_at`)) WHERE `state` <> 'deleted': a device's live VMs created or taken since a time, whose disk the hub reserves until a measurement holds it (`agent_hub.scheduler.diskroom.reservations`; built concurrently, hub migration `20261220024001_vm_device_counted_index`, ADR-1191)
  - Partial index `vm_device_stopped` (`device_id`) WHERE `state` = 'stopped': a device's stopped VMs, whose disk the hub reserves while an occupying session names one (its restart; built concurrently, hub migration `20261220024002_vm_device_stopped_index`, ADR-1191)
  - Notes: reported by runner; `upgrade` is the switch status of an outdated workgroup VM (`contracts/common.json#/$defs/vm_upgrade`, NULL once current), `replaced_by` the VM of the newest golden that replaced it; `switch_requested_*` a member with administration rights who asked for the switch now (until the VM is current or deleted, ADR-093)

Model access with fallback (KOR-50, migration `0025_model_fallback`,
[ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §§4–5) adds `task.model_consent` bool
default false (a person allowed DFX access for the task while its own access is used up), `session.wait_until`
timestamptz NULL and `session.dfx_choice` bool default false (the wait of a session suspended with
`model_quota_exhausted`) and `task_attention.wait_until` timestamptz NULL (the time a `quota_wait` / `quota_choice`
record continues by itself).
The model of a task (KONZEPT E-65, hub migration `0094_task_model`,
[ADR-641](../adr/641-choose-the-model-of-every-task.md) §1) adds `task.model_id` text NULL (the form of a model ID):
the model chosen for the task, NULL for the owner's default (`user_settings.model_id`).
HOT-52 (hub migration `0074_github_wait`): `session.github_wait_until` and
`session.github_wait_at` timestamptz NULL - the earliest end of the GitHub quota waits of the session's operations and
the device time of that report (item `session_wait` with `cause: github_quota`); a live session's wait is a wait of its
task for `github_wait` with that time (`pending/github_wait` while nothing of the task works, ADR-4759).
FIX-02 amendment 2026-12-11 (hub migration `20261210235036_retry_wait`):
`session.retry_wait_until` and `session.retry_wait_at` timestamptz NULL - the time the runner continues by itself the
turn of the session that a model error ended and the device time of that report (item `session_wait` with
`cause: model_retry`); a live session's time that has not passed gives a task in which nothing works `blocked/model_retry` with that time (ADR-4686).
The hub writes the time of its own continuation there as well (`model_wake`), and a transition to `working` clears it (ADR-4686).
A time that passed at most 60 seconds ago still counts, because the turn starts at that moment; the report `null` of a refused session that rests keeps the time of its hand-over, and the end of an access wait writes the time it ended (ADR-4686).

Process analysis (KOR-53, [ADR-097](../adr/097-process-analysis.md), migration `0039_process_analysis`):
`task.analysis` jsonb NULL (`{scope: org|wg, since, until}` of an analysis task, plaintext metadata of the request);
indexes `session (wg_id, created_at DESC, id DESC)`, `operation (wg_id, created_at DESC, id DESC)` and `audit (wg_id,
seq DESC) WHERE wg_id IS NOT NULL` for the session reads of one workgroup's usage, operations and audit.

Captured tasks (KOR-77, [ADR-107](../adr/107-captured-tasks.md), migration `0044_captured_tasks`): `task.status` text
NOT NULL (`todo`, `inProgress`, `completed`; default `inProgress`), `task.urgency` text NOT NULL (`low`, `normal`,
`high`, `urgent`; default `normal`), `task.assignee_id` uuid NULL (a user of the organization) and `task.topic_id` uuid
NULL (the `ref` of a sealed `topic.profile` event of the organization) - IDs and codes only.
Existing tasks are
`completed` when closed and `inProgress` otherwise.
The BEFORE INSERT OR UPDATE trigger `task_status` keeps closed ⇔
completed (a row written `closed` gets `completed`, a row leaving `closed` with `completed` gets `inProgress`) and the
check `task_status_closed` states it.
A captured task is a row without any session: state `idle`, status `todo`, one
transition `idle`.
Indexes `task (wg_id, status, last_activity_at DESC, id DESC)` and the partial `(wg_id,
assignee_id, …) WHERE assignee_id IS NOT NULL`, `(wg_id, topic_id, …) WHERE topic_id IS NOT NULL` bound the filtered
lists.

Jira-like tickets ([ADR-455](../adr/455-jira-like-tickets.md), migration `0082_task_links`): the links between two tasks
are the table `task_link` above; custom fields, their values, labels and saved views are sealed events
(`topic.fields`, `task.fields`, `label.profile`, `view.profile`, `04-crypto.md` §4.3) and add no column.
The history of
a task is read from its audit rows (`task.create` carries the initial `urgency`, `assignee_id`, `topic_id` and
`imported`, §2.9) and its signed events; there is no history table.

The query language ([ADR-906](../adr/906-work-management.md) §6, work package WM-10) adds no table and no column:
the hub part of a query is a filter, an order and a grouping that a request carries, and its fields and functions
read three tables and no other: the columns of `task` (every field but two), the attention record of the task in
`task_attention` (the fields `overview` and `situation`) and the links of a task in `task_link` (the list function
`linkedTasks`, which reads `task` once more for the task it names); a saved filter is a sealed event
(`filter.profile`, `04-crypto.md` §4.3), removed from the lists by a mark in a newer version of it.
The list function
`watchedBy` of WM-16a (ADR-906 §9) reads, beside those, the open rows of `task_watcher` with their task and the
person's access to its workgroup (`wg_access`, `wg`, `org_member`); it adds no table, column or index either.
The fields of the time of WM-16b (ADR-906 §9) read the two estimate columns of `task` and, for `time_spent`, the
column `task.spent_seconds`, which the triggers `work_log_spent` and `work_log_spent_void` keep equal to the sum of
the task's live work logs (§2.4.8).
The fields `start` and `due` of WM-09 (ADR-906 §5) read the two date columns of `task` (§2.4.10) and are of the kind
`day`, a calendar day without a time zone.

Tasks the system books as completed (HOT-53, migration `0058_task_completion`): `task.completed_by` text NULL (`user`,
`system`, `agent`) names who closed a task as completed - a person, the system after the pull requests the task opened
all ended or once its result was delivered (ADR-4681), or its own agent; NULL while it is open and for a task closed before the migration (check
`task_completed_by`: set only while `closed`; every path that leaves `closed` clears it).
`pr_link.outcome` text NULL
(`merged`, `closed`), `pr_link.outcome_at` (GitHub's time of it) and `pr_link.outcome_seen_at` (the hub's time of the
device's report) record what became of a pull request a task opened (check `pr_link_outcome`: all three or none).
An outcome the hub booked from the conflict watch before the device reported it has the hub's time of the watch's read
as `outcome_at` and the hub's time of the booking as `outcome_seen_at`, until the device's report brings GitHub's time.
The hub serves `outcome` and `outcome_at` on every link row and counts a task's links on its row (`pr_links`, and
`pr_open` = those whose `outcome` is NULL; contracts/changes/PR-LINKS.md); nothing of it is stored twice.

The facts of a conversation that no longer fits (ADR-064 section 1a, hub migration
`20261210234751_context_overflow_fallback`): `session.overflow_at`, `compaction_started_at`, `compaction_finished_at`,
`turn_failed_at`, `turn_finished_at` and `answered_at` (timestamptz, nullable) - the newest guest time (`at`) of each fact of the audit
`session.context_fact`, and `context_fact_received_at`, the hub's receive time of the newest report; the audit rows
keep every report.
`agent_hub.sessions.overflow` ends a session from them.

The end of a turn that was checked (ADR-4681 section 7, hub migration `20261231220800_session_turn_checked`):
`session.checked_turn_seq` integer NULL is the `seq` of the newest `idle` transition of a main session whose final text
its guest checked for an early stop without a finding (outbox audit `session.turn_checked {rule, scope?}`).
A turn without that proof and without a case of the check counts as unchecked (`agent_hub.tasks.pending`).
`session.worked_turn_seq` integer NULL (hub migration `20261231235000_session_turn_worked`) is the newest of these turn ends whose last instruction of a person asked for work (`scope` `work` of that audit).
Only such a turn end settles an early stop of an earlier turn.

What a device proved about a main session at rest (ADR-4681 section 8, hub migration `20261231220900_session_rest`, outbox audit `session.rest {workspace, terminal, attaches?}`):
`session.rest_seq` integer NULL is the transition the newest report is bound to, `rest_workspace` text NULL (`git`, `git_unsaved`, `unknown`) says whether git holds every file of the session, `rest_terminal` boolean NULL whether a terminal is attached, and `rest_at` timestamptz NULL when the hub received it.
A report from before the session's newest `working` transition says nothing about its present rest.
`session.terminal_attaches` integer NULL (hub migration `20270101120600_session_terminal_hold`) is the number of the newest terminal the session's device joined a tunnel for, written before the tunnel is paired, and `rest_attaches` integer NULL how many terminals the newest report covers.
While the first is greater, or the report names none (an older runner), the hub closes no task on it.
On the device, `runner.context_session.terminal_attaches` integer counts the terminals granted on the session, and `terminal_open` boolean says that one was granted and not seen gone yet (runner migration `20270101120500_terminal_attaches`).
On the device, `runner.context_session.rest_reported` (runner migration `20261231150500_rest_reported`) keeps the last report of the present rest.
`runner.context_session.workspace_state` text NULL (same migration; `git`, `git_unsaved`) keeps the newest answer of this rest to whether git holds the workspace: from a checkpoint, or from an export the guest refused for its conversation alone (`detail.cause` `workspace_clean`, `workspace_unsaved`).
`git` is an answer only when the file modes were compared as well.
For that `runner.git_tree.executable` bytea NULL (runner migration `20270101173843_git_tree_executable`) holds the executable files of a recorded commit in the form of `files`, NULL where nobody knows whether the directory held git's modes.
A later request without an answer leaves `workspace_state`, and the next turn or a person's terminal clears it.
Of a session that is or was the main orchestrator it is never reported: its rest is always `unknown` (`05-runner.md` §17.6).
Runner migration `20270101234653_rest_modes_proof` cleared every stored `git` once, because it may have come from contents alone.
It marked each resting session it took the answer from (`recheck` boolean NOT NULL default false): the workspace is checked again once the corrected report `unknown` is queued, and the mark ends with that request or with the next turn.
Runner migration `20270102052000_former_orchestrators` marked in `runner.orchestrator_session` the sessions that may have been the orchestrator before `20270102034527_orchestrator_session` kept that mark, so no checkpoint of them is asked for.
No stored time tells whether a session ended before or after the mark came, since the clock of a device can be set back or forward.
The migration compares the transactions that wrote the row of the session and the row of `20270102034527` in `runner.schema_version` (`xmin`).
It can meet these kinds of sessions; "before" and "after" mean that order, whatever `ended_at` says:

- A subagent (`depth` above 0): no mark, its due checkpoint stays; only a main session can be the orchestrator.
- A main session that has not ended: no mark, its due checkpoint stays; if it is the orchestrator, its row of `runner.orchestrator` gave it the mark.
- A session with a mark, from its row of `runner.orchestrator` when the mark came or from its pairing since: it keeps the mark, and what is due ends.
- Ended before, in a private organization on a platform device: it gets the mark, and what is due ends, because nothing tells it from a former orchestrator.
- Ended before, in an organization whose verified log this device does not hold (`runner.log_entry`): the same.
- Ended before, in an organization whose verified log says that it is not private: no mark, its due checkpoint stays.
- Ended before, on a device of an organization itself, which the keys of the source `package` in `runner.scope_key` tell: no mark, its due checkpoint stays.
- Ended before, and its row was written again after the mark came: no mark, its due checkpoint stays as on the runner before, because the order proves nothing any more.
- Ended after, without a mark: no mark, its due checkpoint stays; it is an ordinary session.
  One exception: an orchestrator whose takeover the guest answered but whose answer was lost before the mark came has none either, as on the runner before.

A request of an ended session that was dropped is never made again, by the runner before or by this one, so the migration changes none of an unmarked session.

The "no PR" mark (contracts/changes/DRAFT-PR.md, migration `0066_pr_missing`): `session.draft_missing_since` timestamptz
NULL is the first change of a repository the session's task made without a pull request its guest knew, as the device
reported it (outbox audit `session.pr_missing {since}`; the first report of a session stays).
The task row names
`no_pr_at` = the earliest of its sessions plus ten minutes (`NO_PR_AFTER`) while the task is open and has no `pr_link` whose
`outcome` is not `closed`; the task list shows "No PR" from that time on.

Agreements with people ([ADR-351](../adr/351-agreements-with-people-on-the-platform.md), migration
`0054_person_requests`): `task.request_operation_id` uuid NULL (the `person.request`, or `task.capture` of ADR-2778, that captured the task, unique
where set; the session of a `person.request` is pinged with the answers), `task_attention.ref_kind` also `user` (`needs_decision/assigned`:
the person a `todo` task captured for another person than its owner waits for), the notification kind `task.reply`.

Device failure (KOR-58, ADR-087, migration `0031_device_failure`): `device.offline_since` (hub time the device went
offline; cleared by a connect or heartbeat); `session.interrupted_at` (an active session of a failed device; it
stays) and `interruption_ended_at` (its device was back before a move; interrupted while the first is newer),
`failover_of` (the lost session a successor continues), `redeliver_event_id` (the prompt a lost session hands to its
successor again), `restore_object` (the checkpoint pinned for a successor).

A task that moves off a device short of room (ADR-631, hub migration `0103_task_move_marks`; a mark is set by the job of ADR-631 and for a task whose work VM start is stuck (ADR-953 decision 4, its audit row `task.queue_wait` `moving` names the request), always since ADR-1284;
an open mark is cleared by the job's `marks.expire` and at the end of the session, whose carry-over completes the move, and kept in `session_release`): on the main session the hub asks to release, the mark `release_requested` - `session.release_requested_at` (hub time of the request;
not a state, the session keeps its state) and `release_closed_at` (cleared again on `busy`, without an answer within `RELEASE_TIMEOUT`, or at the end of the session;
the mark is open while the first is set and the second is not), `release_target` (the device with room the hub chose, `ON DELETE RESTRICT`), `release_cut` (the request cuts a turn that waits for a work VM, ADR-631 §6) with `release_event_id` (the queue prompt of that turn, set exactly with a cut;
CHECK `session_release_mark`), `release_outcome` (`releasing`, `cutting` or `busy`, the device's outbox item `session_release`) and `release_need_mib` (integer ≥ 0: the task's need at the request - its work VMs and its starts waiting in a VM start queue -, booked on the target while the mark is open and for the next session until it has a VM,
also after the device withdrew the waiting start at a cut; CHECK `session_release_mark`: set exactly when `release_requested_at` is set, kept after the mark is cleared like `release_target`);
on the next main session a move created, `moved_from` (the released session, unique: at most one next session per release) and, after a cut, `failover_of` = the cut session, read as `session_row.cut`; on the task, `task.moved_at` (its newest move to another device: the cooldown `MOVE_COOLDOWN` of the job `capacity.rebalance`;
a request answered `busy` or not answered starts none) and `task.move_after_turn` (set while a turn that could not be cut runs, ADR-631 §6 step 5).
The reason with which the device ends a released session `stopping` and `stopped` is the session failure reason `device_short` (`contracts/enums/session-failure-reasons.json`), the reason of the request and of the audit row `task.moved` is `contracts/common.json#/$defs/move_reason`.
The `release_*` columns hold only the newest request of the session, which the next request replaces; every request, answer, cut and clearing is kept for good in `session_release` [AO] (KONZEPT E-66, the hub does not delete; table above), and `moved_from` restricts the delete of the session it names (`ON DELETE RESTRICT`).
A test run handed to a device with room was booked on the operation row (`operation.handed_to`, `handed_object`, `handed_mib`) and a handed CI check in `hub.ci_handover` (migration `0105_handed_runs`); since the ADR-631 addendum of 2026-12-12 nothing is handed and nothing writes them, the rows written before stay (E-66);
a child placed on another device keeps its instructions in `child_prompt` and each run of its jobs in `child_jobs` (migration `0104_child_prompts`, §2.5, implementation step 4); the hub accepts the outbox item `child_prompt` from migration `0086_child_prompt_item` (the contracts).
`session.outside_claimed_at` (timestamptz NULL) and `session.outside_claim_position` (bigint NULL, ≥ 0; migration `0108_outside_claims`, ADR-775 section 3, LOKI-02): the hub's time of the newest claim of a start or resume of the session outside the permitted model access (`POST /v1/device/loki/claim`) and, while that claim is open, the position of the device's outbox at it;
the admission of a log query counts the session as outside while the position is set, and the hub clears it when it applies a transition of the session that changes its state, other than `resuming`, from a higher position.

Platform recovery (HOT-51, ADR-371, migration `0059_session_recovery`): `session.recovery_of` (the failed main session
the hub's automatic next attempt continues), `recovery_cause` (its failure reason, a session failure reason),
`recovery_attempt` smallint (the number of the attempt in the row of automatic attempts since the last session a
person caused or the last session that finished a turn and went on with the next, ADR-371 addendum of 2026-12-11) and `placed_at` (hub time the scheduler placed the session on a device; the watchdog of the
transitional states measures a placed `requested` session from it).

#### 2.4.1 Session states

> Target of [ADR-5806](../adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): the states `suspended` and `resuming` are removed with the pull request of step 9 of ADR-5806.
> Until it is merged, the states below are the built state.

`requested` → `vm_assigning` → `vm_ready` → `sandbox_ready` → `agent_starting` → `prompt_delivering` →
`working` ⇄ `idle` → (`suspended` ⇄ `resuming` → `working`) → `stopping` → `stopped`; any state → `failed`.
`ready_at` = first `prompt_delivering`; `first_working_at` = first `working` (= prompt accepted by the
UserPromptSubmit hook).
Task state is derived, the first that holds: `closed` stays `closed`; a part of the task works ⇒ `working`;
main session without a device or interrupted by the failure of its device ⇒ `scheduling`; main session that starts or resumes ⇒ `starting`;
a part is unknown ⇒ `unknown`; a part waits ⇒ `pending`; main session failed ⇒ `failed`; else `idle`.
A task works only while the hub knows that a part of it runs ([ADR-4759](../adr/4759-a-wait-has-a-state-of-its-own.md), `agent_hub.sessions.work` and `agent_hub.sessions.derive`): a session in a turn on a device that answers, or an operation a machine carries out right now (a test from the moment its VM runs it).
A task of which nothing works while something of it waits is `pending`, with the cause of its oldest wait as `state_reason` and the beginning of that wait as `state_at`; one whose device does not answer is `unknown` with the reason `device_silent`.
A test the hub placed is judged by its attempt (`run_placement`), and one the runner carries out itself, or that joined the run of another operation, by `operation.test_vm`; without either the task is `unknown` with the reason `test_unreported`.
A `mail.send` or `telegram.send` with an open row of `vault_send` (`confirm_by` set, `decided_at` NULL, `until` not passed) waits with the cause `confirmation` since `asked_at`, and `task_attention` names the person of `confirm_by` (`ref_kind` `user`, `needs_decision/confirmation`).
`task.waits` (jsonb, hub migration `20261231131318_task_waits`) holds every part that waits or is unknown, the oldest first and at most 20 (always the oldest of every cause), also while another part works: `{cause, since, until, session_id, operation_id}`, the causes of `contracts/common.json#/$defs/wait_cause`.
`session.meaning` (jsonb NULL, hub migration `20261231161500_session_meaning`) holds what a session does, `{kind, cause, since}` with `work`, `wait`, `rest`, `end` or `unknown`, written in the statement that stores the waits of its task and only where it changed.
A row without it is read as resting or ended by its state and as unknown in every other state.
The partial index `task_active` (hub migration `20261231131418_task_active`) holds every task that works, waits or is unknown.
An operation of an ended or interrupted session, or of one on a retired device, counts as nothing.
An instruction to a subagent (`subagent.instruct`) that waits behind a subagent whose refused turn still waits, or that is suspended and has no model access, and a session whose access order names no access because none exists are no part either (ADR-4686): the attention record of the resting task names what holds them.
The hub derives the state at a write of a session or an operation of the task.
A device that goes away, returns or is retired and a test that is placed, starts or ends on a machine write neither, so the subscriber of their signals (`device.presence`, `device.retired`, `run.placement`; `agent_hub.sessions.signals`) derives the tasks with a working session, a running operation or a running test on that device at once.
The subscriber derives the tasks of which a session on the device is being woken for the end of a step as well (ADR-4685): only the attention record of such a task depends on the device.
After a retirement it also derives the tasks with any open session on the device, because a session that rested there has ended for the hub.
After that the records of the tasks follow that depend on the device while no part of them does, for example for a waiting prompt or a due continuation of a resting session there (`agent_hub.attention.signals`, ADR-4783).
The record of a task that waits for a place follows a change of the devices of its organization (`log.appended`, `device.retired`), and that of a continued turn its time (`attention.timed`, which wakes the job `attention.waits`).
That job settles the state of the task in the same step as its record, so at the last time of a continuation both change together (`agent_hub.attention.signals.settle`).
The record of a task whose device joined the tunnel of a person's terminal follows that join (`terminal.held`, ADR-4681 section 8).
A heartbeat that clears an offline time left on the row of a device whose connection lives emits `device.presence` as a connect does; only a connect through a hub process of an older release leaves such a time.
The signal stores nothing itself: what follows it is the one derivation, so the heartbeat stores no state a connect of the same device would not store (ADR-4581 section 1).
The job `operations.expire` compares beside that path every 30 seconds (`agent_hub.operations.jobs.settle_lagging`).
It derives every task that works, waits or is unknown or has a running operation, a session of the index `session_unsettled` or an open session on a retired device whose stored meaning is not `end`, corrects each whose stored state disagrees, and logs each one it corrected, once.
It corrects them in transactions of one to ten tasks, as many as fit into a hold of the audit lock of 50 ms by the time the transaction before took, with a pause between two of them, and goes on in the same pass until none is left or its time to try for that lock runs out (ADR-4759 section 6).
The 50 ms are a target and no limit: a transaction whose tasks are slower than those of the one before holds the lock longer, and the next one is smaller then.
The passed end of a wait has no event, so that correction is not logged.
Its log line names a correction as a lag it corrected, whose signal was still queued or lost by the event path, never as a proven loss; it does not find a resting task that is only being woken, whose record follows by the signal alone.
So `idle` without a reason means that no session of the task works, that nothing of it waits, and that no device of it is silent.
A turn a stop by the model provider ended that the platform continues at a known time leaves the task `pending` with the reason `model_retry` while nothing else of it waits.
The wait in `waits` and the attention record `blocked/model_retry` name that time, the record with `wait_until` and `since`.
Once nothing continues it the task is `idle` with the class of that stop and the record is `needs_decision/model_refused` (ADR-4686).
`GET /v1/tasks/{task}` names it as `retry_at` whichever record wins, since a quota wait or a blocking operation outranks `blocked/model_retry`.
A session row keeps the stop as its `state_reason` while the session is `idle`, `suspended` or `resuming` without a reason of that state; its next `working` or its end ends it, and a pause or a resume with a reason of its own names that reason while it lasts.
Whether the last turn of a task's main session was refused is therefore no column: `GET /v1/tasks/{task}` reads it from the session's transitions over its whole history and serves it as `main_stop` (`agent_hub.sessions.derive.main_stop_sql`).
The supervision of unfinished pull requests (ADR-1490) takes such an `idle` for a turn end as it takes one without a reason.
The hub writes the state where a session changes and where an operation is registered, changes its state or expires (`agent_hub.sessions.taskstate.settle`); no reader derives it again.
An `idle` task whose newest turn the model provider refused carries the stop as `state_reason` (`model_rate_limit`, `model_overloaded`, `model_server_error`, `model_authentication_failed`, `model_billing_error`; `contracts/common.json#/$defs/model_stop_reason`) and its time as `state_at`.
The runner reports the class as the reason of the session's `idle` transition, so the session row carries the same reason while it is `idle`, and the hub reads it from the session's transitions for the task: the newest of a `working` transition and such an `idle` one of each resting session decides, so the next turn that works clears it.
A main session that failed `agent_exited` after its turn had ended (it was `idle`, or `suspended` with `device_restart` or `vm_lost`) with nothing of it open leaves the task `idle`, not `failed` (`agent_hub.sessions.recovery.rests`, ADR-076 addendum of 2026-12-14).
So does a main session the hub's watchdog ended `stalled` in a resume that began after its turn had ended (`idle` after its newest `working`, no cut) with nothing of it open (`agent_hub.sessions.recovery.resume_stalled`, task 01a29cae of 2026-12-22).
Not one that was `suspended` after its turn for a reason other than the idle timer, `device_restart` or `vm_lost` (a credit, budget, model-quota or model-switch pause): its device resumes it for a continuation the hub cannot see.
Open means a cut-off turn, an undelivered prompt or a continuation of a model error that was due when the session ended; the session row keeps `failed` and its reason.
Open also means work below the session when its rest began: a subagent of its tree whose newest turn had not ended, or an operation of the tree that was not final then (`agent_hub.sessions.recovery.open_below`).
The hub keeps `session.retry_wait_until` of an ended session as it was at its end (a later `session_wait` with `cause: model_retry` changes nothing), so that fact does not change after the failure.
A session a person stopped is `stopping` before it fails, so its turn never counts as ended this way and its task stays `failed`.

#### 2.4.2 Context checkpoints and pull-request links (KOR-33, ADR-072)

- Table: `context_object`
  - Columns: `id` uuid PK (UUIDv7 of the author device), `org_id`, `wg_id`, `task_id` → `task` **on delete cascade**, `session_id` (a main session), `author_id` (device), `state` CHECK in (`uploading`,`complete`), `chunks`, `size` (sealed bytes stored so far), `epoch` NULL, `digest` NULL, `manifest_text` NULL, `sig` bytea NULL, `created_at`, `updated_at` (last chunk), `completed_at` NULL,
    `kind` CHECK in (`context`,`log`,`workspace`) default `context` (`context` a checkpoint, the only kind the hub takes; `log` - the output of a test run or work VM job, ADR-080 §3 - and `workspace` - the sealed copy of a workspace or head archive a handed test run or CI check carried, ADR-631 §8,
    migration `0105_handed_runs` - were written until the addenda of ADR-080 and ADR-631 of 2026-12-12 only:
    the hub stores no copy of code, refuses both kinds at the upload and completes no upload of them begun before;
    the rows stay (KONZEPT E-66), a stored log is read by the members with `task:read`, a workspace copy by nobody;
    listing, pruning by `AGENT_HUB_CONTEXT_KEEP`, the device state's `context` and the device downloads see only `context`; `released_at` was set until 2026-12-12 when no run or check used a workspace copy any more, and nothing sets it since; neither `contexts.expire` nor `storage.context_retention` removes a workspace copy)
  - Notes: `complete` ⇔ `completed_at` set, and then epoch, digest, manifest and signature are set.
    Only complete objects are listed or downloaded.
    Newest first = (`session.created_at` of its session, `id`) descending (`03-api.md` §4.6.3); beyond `AGENT_HUB_CONTEXT_KEEP` per task (default 1, `agent_hub.config.DEFAULT_CONTEXT_KEEP`; 3 before HOT-37 part 2;
    each at most `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB since 2026-12-08; no log is stored since 2026-12-12, ADR-080 addendum of 2026-12-12) they are deleted (moved to the archives, §2.10) at the next commit (never one pinned for a successor that has none of its own, HOT-37, ADR-111 §1);
    a checkpoint holds the transcript and a git reference (`git.json` v2: repository, branch, pushed and unpushed commit per repository directory) and no workspace - the hub stores no copies of code (rule E-67, ADR-072 addendum 2026-12-12; until then it held what git did not hold);
    the checkpoints and logs of a task closed `AGENT_HUB_CONTEXT_CLOSED_DAYS` (default 30) days ago leave the table by the job `storage.context_retention`; no bundle of `github.bundle` enters a checkpoint (ADR-111 addendum 2026-12-08, point C); uploads without a chunk for 6 h leave it by the job `contexts.expire`;
    since E-66 every such delete copies the object into `context_object_removed` and its chunks into `context_chunk_removed` (§2.10).
    Since decision B of 2026-12-14 (`20261214164822_narrow_archives`) the chunks of a checkpoint a newer complete checkpoint of its session supersedes are deleted without a copy.
    Since the owner's decision of 2026-12-15 the operator may also remove by hand (`agent-hub storage-cleanup`) the complete checkpoints above 32 MiB sealed before 2026-12-11 and the logs taken before 2026-12-13 of tasks no session works on, and then their archived chunks (ADR-111, second addendum 2026-12-15).
    Quota sums count every object of the org in the live table (except a released `workspace` object)
    A partial index WHERE `kind` = 'context', `context_object_counted` (`org_id`, with `size`), built concurrently, hub migration `20270102075500_context_object_counted`, holds what the sum at each stored chunk reads (`agent_hub.contexts.store.USED_SQL`).
- Table: `context_chunk`
  - Columns: (`object_id` → `context_object` on delete cascade, `chunk_index`) PK, `ct` bytea (sealed chunk, `04-crypto.md` §4.11), `sha256` bytea
  - Notes: ciphertext only; inside the transactional backup
- Table: `context_start_failure` (migration `0073_context_start_failures`)
  - Columns: `session_id` uuid PK, `task_id` uuid, `object_id` uuid (index on both), `failed_at` timestamptz
  - Notes: a main session whose start failed (`sandbox_failed`, `agent_start_failed`) before the agent it restored from checkpoint `object_id` ran, as its runner reported it (`restored_object`); the device state then does not offer that checkpoint to the task's next main session, and never after two rows (`agent_hub.contexts.start_failures`); no foreign key, rows go with their task;
    in the org export by task
- Table: `browser_watch` (UNLOGGED, KOR-44)
  - Columns: (`session_id`, `instance` text) PK, `until` timestamptz, `kbps` integer
  - Notes: the watch lease of one hub process for a session's platform browser (13-work-vm.md §13.6): written when the process's first stream watches, renewed every 10 s (`until` = now + 30 s), deleted when its last watching stream ends; not backed up
- Table: `browser_live` (UNLOGGED, KOR-44)
  - Columns: `session_id` uuid PK, `browser_id` text, `seq` bigint, `frame` jsonb (sealed frame, `04-crypto.md` §4.13), `received_at`
  - Notes: the latest live frame of a watched session only (overwritten per frame, deleted with the last valid lease); ciphertext only; frequent updates of rows up to 512 KiB rely on autovacuum (unlogged, never in a backup)
- Table: `pr_link`
  - Columns: (`wg_id`,`epoch`,`tag`) PK, `task_id` → `task` on delete cascade, `session_id` NULL, `created_at`, `sealed` text NULL (KOR-48), `linked_by` uuid NULL (KOR-48), `assignee_id` uuid NULL (see below);
    CHECK exactly one of `session_id`, `linked_by`; index `pr_link_list` (`wg_id`, `created_at` DESC, `epoch` DESC, `tag` byte order DESC);
    `assignee_id` is the responsible person a member set for the link by hand, null: the responsible person of its task (the same concept and form as `task.assignee_id`, no FK, E-66; `20261214115742_pr_link_assignee`, contracts/changes/PR-AGE-RESPONSIBLE.md);
    index `pr_link_session` (`session_id`) (hub migration `0079_pr_link_session`: whether a session registered a link, asked on every log chunk and work VM metric sample, 16 §18.6);
    partial index `pr_link_open` (`wg_id`, `created_at` DESC, `epoch` DESC, `tag` byte order DESC) WHERE `outcome` IS NULL (hub migration `20261212090638_pr_link_open`: the links without an outcome; the open list of a workgroup reads `pr_link_state` since `20261229143000_pr_link_state`);
    `same_epoch` integer NULL and `same_tag` text NULL, both set or both null: the oldest link of the same pull request in the workgroup, which a device or member named with this link's tag (contracts/changes/PR-LINK-SAME.md, `agent_hub.contexts.same`);
    the marks group the links of one pull request, whatever their state, and the open list and its figures count each open pull request once by the rule of 03-api.md (`POST /v1/workgroups/{wg}/pr-links/same`);
    partial index `pr_link_same` (`wg_id`, `same_epoch`, `same_tag`) WHERE `same_tag` IS NOT NULL (hub migration `20261222135500_pr_link_same`);
    index `pr_link_root` (`wg_id`, `same_epoch` or else `epoch`, `same_tag` or else `tag`), built concurrently (hub migration `20261224232700_pr_link_root`: the links of one pull request by one key, for the open list and its figures)
  - Notes: opaque HMAC tag of a pull request (the tag carries neither repository nor number; a named link keeps both in `pr_link_pull`, ADR-1316 D-2); the first task keeps a tag, except that the device's link replaces a person's (ADR-084 §1) and the creator's registration takes over the link of an adoption or of a `github.merge_base` (ADR-608).
    `sealed`: the AEAD body naming the pull request (`04-crypto.md` §4.11a; 379 b64u characters, NULL for a link an older runner registered); `session_id`: the session whose device registered it after `github.create_pull_request`; `linked_by`: the user who linked it by its address (migration `0028_pr_index`).
    With `pr_link_watch` and `pr_link_notice` (ADR-608, only its tag, an HMAC conflict key and a sealed notice), `pr_involvement` (ADR-650), `pr_link_auto_merge` (ADR-695), `milestone_pr` (ADR-1049), the `pr_fix*` tables (ADR-1088) and `pr_link_pull` (ADR-1316 D-2, repository and number in the clear) the tables the "no pull-request table" guard of ADR-014 allows (`test_no_pull_request_table`)
- Table: `pr_link_pull` **(new, ADR-1316 D-2)**
  - Columns: (`wg_id`,`epoch`,`tag`) PK (no FK: a tag may be named before a link has it), `org_id`, `repo` text (`owner/name` in lower case), `number` int (> 0), `source` text (`device`, `member`), `named_by` uuid NULL (the session, or the user), `named_at`,
    `state` text NULL (`open`, `merged`, `closed`), `github_at` NULL (GitHub's `updated_at` of that state), `read_at` NULL (the hub's time of the read or delivery; the three all or none),
    `read_error` text NULL (the App client's codes of `core_repo.read_failure`, `rate_limited` also for a hold of the budget;
    `not_installed`; `not_configured` without an App; `failed` before GitHub named the installation's repositories once; while set, a stored `merged` or `closed` does not count, a stored `open` still does), `tried_at` NULL, `read_reset_at` NULL (the time a held budget reads again, only with `rate_limited`),
    `claim_id` uuid NULL (the mark of the claim that reads the row: an accepted answer removes it, a failure or hold of that claim writes only while it is there);
    index `pr_link_pull_number` (`repo`, `number`); writer grants SELECT, INSERT, UPDATE; history trigger `pr_link_pull_history` (bump columns `read_at`, `tried_at`, `claim_id`: an update that moves only them keeps nothing)
  - Notes: the pull request of a tag in the clear (hub migration `20261222193000_pr_link_pull`, contracts/changes/PR-LINK-PULLS.md, `agent_hub.pulls.linked`):
    named by a device's involvement row with `pull` (the first name stays) or by a member (`POST /v1/workgroups/{wg}/pr-links/pulls`, replaces only a member's);
    the hub's own state of it comes from its installation's read or a `pull_request` delivery (the newer `updated_at` wins; an equally old read only for its own claim), and a failed read keeps the state.
    A read or delivery writes only the rows of the organization it belongs to (the read's installation; for a delivery the organizations whose installation reaches the repository in `installation_reach`).
    The migration names the tags a device's involvement row named for a core repository before (`core_pull_task`).
    The job gives a closed task's unnamed link without an `outcome` the name of the other links of its group marked same (`pr_link.same_epoch`, `same_tag`) where those all name one pull request and the hub's records tie none of them to another one, never over a stored name (`agent_hub.pulls.linked.spread`).
    The hub deletes no row (E-66)
- Table: `installation_reach` **(new, ADR-1316 D-2)**
  - Columns: `org_id` uuid PK, `repos` text[] (`owner/name` in lower case, sorted), `read_at` NULL (the hub's time of GitHub's last answer), `failed_at` NULL (the newest failed ask),
    `read_only` text[] (the names of `repos` whose installation lacks the right to write contents or pull requests, by the hub's verification of it at that answer, hub migration `20270102001700_installation_reach_read_only`),
    `writable` text[] (those of `repos` of which that very answer said that the installation may write both) and `writes_at` NULL (the `read_at` of that answer), both since hub migration `20270102015100_installation_reach_writable`;
    writer grants SELECT, INSERT, UPDATE; history trigger `installation_reach_history` (bump columns `read_at`, `failed_at`, `writes_at`: only a changed list is kept)
  - Notes: the repositories an organization's installation reaches as GitHub last answered (`GET /installation/repositories`), kept by the hub's synchronizer (the job `pulls.linked`, `agent_hub.pulls.linked.keep_installed`, hub migration `20261222193000_pr_link_pull`);
    `GET /v1/device/core-repos` answers from it (KONZEPT E-93) while `read_at` is younger than an hour (`agent_hub.pulls.tasks.INSTALLED_FRESH_S`), else with the core repositories alone, and a delivery's state is written for the organizations whose list names its repository.
    A failed ask keeps the last answer, and an older answer never replaces a newer one; the hub deletes no row (E-66)
    Names, rights and times of a row come from one answer; where `writes_at` is not `read_at`, as after an answer a hub of before kept, or a name is neither in `writable` nor in `read_only`, nobody knows the rights.
    A delivery about an installation itself (`installation`, `installation_repositories`, `installation_target`) makes the job verify the installations again and ask GitHub at once (`agent_hub.pulls.linked.installation_told`); the ask every 300 seconds is the safety net.
    A changed answer that ask finds without such a delivery is logged as a defect of the event path, by the number of repositories (`agent_hub.pulls.linked.UNTOLD`).
- Table: `pr_link_watch`
  - Columns: (`wg_id`,`epoch`,`tag`) PK → `pr_link` on delete cascade, `state` text (`clean`, `conflict`, `checking`, `merged`, `closed`), `conflict_key` text NULL (43 b64u), `checked_at` (the newest report that read the pull request - for a link whose first report was `checking`, that report - or the hub's own write below, whichever came last),
    `polled_at` (the newest report at all or the hub's own write below, whichever came last;
    orders the assignment), `conflict_since` NULL, `told_key` text NULL, `told_at` NULL, `told_session_id` uuid NULL, `conflict_at` NULL (the time the conflict became untold - its first report, or the first key after one a session of the task was told of; a newer key of a conflict nobody was told of (the base moved) keeps it;
    read as `GREATEST(conflict_at, conflict_since)`, so a `conflict_at` the previous hub code left behind never outlives a newer `conflict_since`), `reason` text NULL (`pending`, `unopened`, `owner_gone`, `no_owner`, `identity`, `not_connected`, `repo_not_allowed`, `quota`, `github`, `failed`, `handed`, `waiting`, `in_turn`, `keeper`; hub migration `20261212151132_pr_watch_bound`),
    `text_codes` text[] NULL (the codes of the rules the pull request's title and text break under its repository's rule, empty when they keep it; the comment gate's codes)
    and `text_at` NULL (the report that judged them; both or none; hub migration `20261214113029_pr_watch_text`, CONTRIBUTING.md "Pull request text");
    `repo_id` uuid NULL → `core_repo` and `number` int NULL (> 0), both or none: the link's core pull request as the watching device named it in the clear,
    kept only for a listed coordinated core repository of the core organization (ADR-1316 P3, hub migration `20261221213001_pr_watch_pull`),
    so the assignment joins the link to the reader's row of `core_pull` - only while `core_pull_task` ties that pull request to the link's watching task;
    `text_mark` text NULL (SHA-256 in hex, the same migration): the hub's mark of its reader's state - head, base branch, GitHub's `updated_at`, base tip - and of the version of the text check (`hubfacts.TEXT_VERSION`), under which the device last judged the title and text because the hub asked for it, null when no such judgement was reported (the hub asks again once the mark moves);
    CHECK `conflict_key` and `conflict_since` exactly with `conflict`, the three `told_*` all or none
  - Keys: index `pr_link_watch_reader` (`wg_id`, `epoch`, `tag` COLLATE "C") WHERE `repo_id` IS NOT NULL AND `state` <> `merged` (hub migration `20261222225014_pr_link_watch_reader`: the candidates of `watch.reader_ended` in the order it locks them);
    partial index `pr_link_watch_pull` (`repo_id`, `number`) WHERE `repo_id` IS NOT NULL (hub migration `20270101174000_pr_link_watch_pull`, built concurrently: the links of a pull request that only their watch row names, for the settings `merging.requests.settings_of` reads)
  - Notes: the merge state of a link as the device of its watching task's newest main session last read it (ADR-608, migration `0093_pr_watch`, `POST /v1/device/pr-watch`): `conflict_key` is an opaque HMAC of the workgroup over base tip, head and tag (`04-crypto.md` §4.11b), never a SHA;
    `told_*` is the conflict a session was told of (it counts for the watching task only while `told_session_id` is one of its sessions); `reason` why the device's last report did not read the link or did not tell its conflict (null when it gave none and for a settled state).
    Three jobs of the hub write it, not a device (ADR-608 amendment of 2026-12-22): first, the job `contexts.pr_watch_outcomes` (`watch.reader_ended`, ADR-608 amendment of 2026-12-22, at most 200 rows per pass) takes a row whose link has no `outcome` and belongs to a closed task,
    whose `repo_id` and `number` name a `core_pull` that `core_pull_task` ties to the link's own task, in a `core_repo` that is listed, coordinated, without `read_error` or `read_failure` and whose `reader` is `ok`,
    and whose `state` is not `merged`; it stores the reader's `merged` or `closed` when that differs from the stored `state`, or `checking` when the stored `state` is `closed` and the reader's is `open` (reopened);
    where the ties of the links marked as one with it say different pull requests, it stores `checking` by the tie of this row alone, and `merged` or `closed` only once all ties say the pull request of this row;
    it sets `state`, `checked_at` and `polled_at` (the pass's time) and clears `conflict_key`, `conflict_since`, `conflict_at` and `reason`; `told_*`, `text_*`, `repo_id` and `number` stay.
    So `checked_at` is the time of the newest report that read the pull request or of this write, whichever came last, and `current` of the link's `watch` counts its 15 minutes from it.
    `polled_at` is the time of the newest report at all or of this write, whichever came last: a report of `checking` for a stored state renews only `polled_at`, never `checked_at`.
    The write reads its candidates by the partial index `pr_link_watch_reader` and each one's link, task, pull request and tie by key, never by a scan of `pr_link_watch` or `pr_link` (ADR-1191).
    Only `core_repo`, the small table of the listed repositories, may be read by a scan (50 rows in one page in the timing seed), which the planner prefers to its primary key at that size.
    The second is the job `pulls.linked` (ADR-1316 D-2, at most 200 rows per pass): a link of a closed task without an `outcome` that no open task watches and whose pull request `pr_link_pull` names, by the reader's state where the reader holds that pull request current (`agent_hub.pulls.held.READER_HOLDS`) and by the hub's own read everywhere else.
    It takes a link only by a name that says the pull request its links marked as one are: the only one they are tied to, without a tie the only one they are named as.
    A member's corrected name sets the ends the old name put on the others of them back to `checking`, unless they are tied or have another name.
    It writes the same columns as the first, inserts a missing row, and writes `merged` or `closed` once that state ended and `checking` once a stored `closed` is open again; a stored `merged` is final.
    The two overlap on a link of a coordinated core repository both take: both read the same reader row and write the same row, and each leaves a row whose state is its target already, so the second writes nothing (module docstring of `agent_hub.pulls.linked`, "Two jobs").
    The third is the job `contexts.link_states` (contracts/changes/PULLS-LINK-STATES.md): a link of a closed task without an `outcome` that no open task watches and whose pull request the hub holds as `merged` or `closed` takes that end, the same columns, also where the first two do not reach the link; a stored `merged` is final.
    It also sets an end back to `checking` that a member's corrected name had to leave, because another transaction held the row, while the row is unchanged and the link has no tie.
    Of several links marked as one pull request whose ties or names say different ones, it writes only the end the hub holds of the pull request they are tied to, on the links that say this one, and nothing where two ties contradict each other.
    Shown as `watch` of `GET /v1/workgroups/{wg}/pr-links`, of the single link read and of the `link` of `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` (ADR-650); the list and the single read add `untold` (ADR-608, amendment of 2026-12-12)
- Table: `pr_link_state` (KONZEPT E-101, contracts/changes/PULLS-LINK-STATES.md, hub migration `20261229143000_pr_link_state`)
  - Columns: (`wg_id`,`epoch`,`tag`) PK → `pr_link` on delete cascade, `state` text (`open`, `ended`, `unknown`), `reason` text NULL (null exactly while `open`; `merged` or `closed` while `ended`; `not_core`, `not_tied`, `not_read_yet` or `read_failed` while `unknown`), `counted` boolean (the link that stands for its pull request, PR-LINK-SAME),
    `person_id` uuid NULL (the responsible person, null only before the first look), `opened_at` (GitHub's opening of the pull request, else the oldest link that goes on), `age_hours` smallint (0, 24, 72, 168: the largest bound it is open for longer than),
    `kept` text NULL (`conflict`, `checking`, `clean`, `unknown`), `untold` boolean, `auto` text NULL (`waiting`, `merging`, `stopped`), `rank` smallint (the place in the order `need`), all four only of a counted open link, `obligated` boolean (its merge obligation is open), `stale` boolean (open for longer than a day),
    `repo_id` uuid NULL and `number` integer NULL (the pull request of the reader the state was read from), `shown` jsonb NULL (what a row of the list shows besides: `watch`, `untold`, `auto_merge`, `obligation`, and `fork` true for an open pull request from a fork, PR-LINK-FORK; null only before the first look), `opened_known` boolean (`opened_at` is GitHub's opening),
    `task_id` uuid NULL (the link's task when the row was worked out) and `watcher_id` uuid NULL (the open task a closed task's link is watched for, ADR-608), by which the lists of the tasks select these links and their totals count them
  - Keys: partial index `pr_link_state_closed` (`wg_id`, `epoch`, `tag`) WHERE `state` = `ended` AND `reason` = `closed` (the ones that may be opened again),
    partial indexes `pr_link_state_listed` (`wg_id`, `state`, `opened_at` DESC, `epoch` DESC, `tag` byte order DESC) WHERE `counted` AND `state` <> `ended`, `pr_link_state_live` (`wg_id`) WHERE `state` <> `ended` OR `obligated`, `pr_link_state_obligated` (`wg_id`, `opened_at` DESC, `epoch` DESC, `tag` byte order DESC) WHERE `obligated`,
    `pr_link_state_watcher` (`watcher_id`) WHERE `watcher_id` is not null
  - Notes: a link gets its row from the trigger `pr_link_state_new` of `pr_link` (enabled always), as `unknown` with `not_tied` and not counted.
    The job `contexts.link_states` (`agent_hub.contexts.linkstates`, every 10 s and at once after the events of `contracts/changes/PULLS-LINKS-FRAME.md`) works out every link that has not ended or owes an obligation and every closed one whose pull request the hub holds as open again.
    The state is the one of the link: one reported closed is `ended` beside another link of the same pull request that goes on and is the counted one.
    It also works out every link a request changed and did not store itself, and 1,000 others of a walk over all, and writes only rows that changed.
    After a changed auto-merge setting of a link these are all links of the same pull request, in every workgroup and ended ones too.
    The job `contexts.link_states_fill` makes and works out the rows of the links of before the migration in short transactions before the hub serves its first request (`at_start`); a link without a row, or with `person_id` null, is what it still has to do.
    It waits for a pass or a fill of another process, tries a workgroup that failed again, and fails when a link stays unfilled: the hub does not start then.
    The lists of `GET /v1/workgroups/{wg}/pr-links` select and sort these rows
- Table: `pr_link_figure` (the same migration)
  - Columns: (`wg_id` (no FK), `person_id`, `age_hours`, `figure`) PK, `links` integer
  - Keys: no foreign key to `wg`, because `agent-hub rebuild-projections` deletes and writes the rows of `wg` again in one transaction: a cascade would delete the figures of every workgroup and wait for the job that writes them.
    Every pass of the job `contexts.link_states` deletes the figures of a workgroup without a row in `wg` and works out none for it
  - Notes: one figure of the links of a workgroup: of one responsible person, or of everybody under the nil ID, that are open for longer than `age_hours` (0: whatever their age).
    `figure` is a state (`open`, `unknown`), a reason of `unknown`, a kept state (`conflict`, `checking`, `clean`, `unread`: none kept), `untold`, an auto-merge state, `obligation`, or `people`, the number of persons with an open link.
    The jobs write them in the transaction of the rows, from the rows, at most about 100 links at a time, and so do a member's change of a link (made, removed, its person, marked same, named, its auto-merge setting) and a device's report of an end, each under one lock per workgroup, so a list and its figure agree in every snapshot; a figure without a link falls to 0 and its row stays (E-66)
- Table: `pr_link_task_total` (the same migration)
  - Columns: `task_id` PK → `task` on delete cascade, `links` integer
  - Notes: the number of links the list of the task holds without `state`: its own and those of closed tasks it is the watching task of; written with the rows of `pr_link_state` for the tasks whose links changed
- Table: `pr_link_outcome_compare`
  - Columns: (`wg_id`,`epoch`,`tag`) PK → `pr_link` on delete cascade, `task_id` uuid (the watching task), `kind` text (`same`, `hub_ahead`, `booked_ended`, `differs`, `time`), `covered` boolean, `left_reason` text NULL (`closed`, `reader`; set exactly when `covered` is false),
    `hub_outcome` text NULL (`merged`, `closed`), `hub_at` NULL, `booked_outcome` text NULL (`merged`, `closed`), `booked_at` NULL, `booked_seen_at` NULL, `hub_changed_at` NULL, `hub_since`, `kind_since`, `changed_at`
  - Notes: since 2026-12-23 (ADR-1316 P8, first slice, hub migration `20261223040233_pr_outcome_compare`): the outcome the hub derives for a covered link from its reader's `core_pull` beside the outcome the link has booked (`pr_link.outcome`, `outcome_at`, `outcome_seen_at`), with the kind of their difference (`agent_hub.tasks.hub_outcomes`).
    Covered is a link for which the watch serves its reader's state (`agent_hub.contexts.watch.WATCHED_OPEN`, `PULL_STATE`, adopted links included, `task_id` the watching task) that a session made; a person's link is left out, since nothing books its outcome.
    Written by the job `contexts.pr_outcomes_compare` while the switch `pr_outcomes_compare` of `src/agent_hub/features.json` is on, only when a value of the comparison changes or the link leaves coverage or returns to it (`changed_at`).
    When the link leaves: after a last comparison when its task closed (`closed`), else with its last values (`reader`, the reader's state is no longer served); a `reader` row gets that last comparison once the reader serves its state again while the link is not open.
    There is no time of the last comparison on the row: a covered row was compared within the newest complete cycle of `pr_link_outcome_compare_cycle`, and its values held then unless `changed_at` is newer.
    `hub_since` and `hub_changed_at` (the reader row's `changed_at` then) stay while the hub's outcome and its time stay, `kind_since` while the kind stays; with `booked_seen_at` they give the hub's lead over the booking.
    A row of a removed link is removed with it (cascade); every change of a watched column and every removal is kept in `row_history` (trigger `pr_link_outcome_compare_history`, E-66); nothing reads the table to decide; exported with its workgroup
- Table: `pr_link_outcome_compare_day`
  - Columns: (`day` date, `kind` text) PK, `changes` bigint (> 0)
  - Notes: since 2026-12-23 (ADR-1316 P8, the same migration): per UTC day and kind, how many times a link's comparison became that kind (a new row or a change of its kind), written in the statement that writes the comparisons; an update only adds; exported hub-wide, as `ui_health_daily`
- Table: `pr_link_outcome_compare_cycle`
  - Columns: `job` text PK (only `contexts.pr_outcomes_compare`), `started_at`, `completed_at` (not before `started_at`)
  - Notes: since 2026-12-23 (ADR-1316 P8, the same migration): one row, the newest complete cycle of the job's passes over every watch row, from the pass that began at the first watch row to the one that reached the last, written by that last window; moved by the job alone; not exported (a position of the job: a restored hub's next complete cycle writes it again)
- Table: `pr_link_outcome_booking`
  - Columns: (`wg_id`,`epoch`,`tag`) PK → `pr_link` on delete cascade, `outcome` text NULL (`merged`, `closed`; null: the hub booked the link open again), `outcome_at` NULL (GitHub's time of it; set exactly with `outcome`), `booked_at`
  - Notes: since 2026-12-23 (ADR-1316 P8, second slice, hub migration `20261223171153_pr_outcome_booking`): the outcome the hub booked on the link from its own state (`agent_hub.tasks.hub_booking`), written by each booking of the comparison's pass while the switch `pr_outcomes_book` of `src/agent_hub/features.json` is on.
    While the switch is on and the link stays covered, `POST /v1/device/pr-outcomes` leaves a link with a row alone: the device's item for it is counted in `pr_link_outcome_report_day`, not written.
    Once the link left coverage (`pr_link_outcome_compare.covered` false), the device's report books it again, except over a merge the hub booked; while the switch is off the device's report books every link again, and the rows stay.
    A row of a removed link is removed with it (cascade); every change of a watched column and every removal is kept in `row_history` (trigger `pr_link_outcome_booking_history`, E-66); exported with its workgroup
- Table: `pr_link_outcome_report_day`
  - Columns: (`day` date, `kind` text (`agrees`, `differs`)) PK, `items` bigint (> 0)
  - Notes: since 2026-12-23 (ADR-1316 P8, the same migration): per UTC day, how many items of devices' reports for links the hub booked had the hub's outcome at the same second (`agrees`) or not (`differs`), written by the report in one statement; an update only adds; exported hub-wide, as `pr_link_outcome_compare_day`
- Table: `pr_link_notice`
  - Columns: (`wg_id`,`epoch`,`tag`) PK → `pr_link` on delete cascade, `task_id` → `task` on delete cascade, `conflict_key` text, `sealed` text (b64u, at most 24000), `created_at`; index `pr_link_notice_task` (`task_id`)
  - Notes: the conflict notice that waits for a session of the task (ADR-608): sealed by the device under the workgroup key (`04-crypto.md` §4.11b, with the person its turn acts for), handed to the device of the task's next live main session and gone once a session took it, the conflict ended or a newer one replaced it
- Table: `pr_link_auto_merge`
  - Columns: (`wg_id`,`epoch`,`tag`) PK → `pr_link` on delete cascade, `setting` text (`on`, `off`, `inherit`), `conditions` jsonb (an object `{github_approvals, checks, quiet_minutes}`), `set_by`, `set_at`,
    `repo_id` uuid NULL → `core_repo` and `number` int NULL (both or none, `20261222193551_pr_link_auto_merge_pull`): the core pull request of the link, its newest task link among its 50 newest involvement rows,
    set by `hub.pr_link_auto_merge_pull()` before the insert of the row and after the insert of a task link of the link; null for a repository the hub does not keep as core and for a link that only its watch row ties to the pull request: its setting counts for that pull request all the same, read through `pr_link_watch` (`merging.requests.settings_of`);
    the `off` of a link only its name ties to the pull request counts as well, read through `pr_link_pull` (`merging.requests.off_at`);
    partial index `pr_link_auto_merge_off` (`repo_id`,`number`) where `setting = 'off'`: an `off` holds for the pull request (ADR-695 §1, amendment of 2026-12-22)
  - Notes: the auto-merge setting of a link (ADR-695 §10 point 1, hub migration `20261211124936_auto_merge`): set by a person with `wg:write` or an admin of the organization (`PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`: the setting replaces the stored one; a request without `conditions` keeps the stored conditions, `{}` clears them);
    without a row `inherit` without extra conditions (a candidate by default since the owner decision of 2026-12-14, ADR-695 "merge by default"; `off` is the opt-out); the extra conditions of decision D1 are the GitHub approvals the head needs, the names of checks that must be `success` and a quiet time after the head's commit
- Table: `auto_merge_state`
  - Columns: (`wg_id`,`epoch`,`tag`) PK → `pr_link` on delete cascade, `state` text (`waiting`, `merging`, `merged`, `stopped`), `reason` text NULL (`enums/auto-merge-reasons.json`), `head_key` text NULL, `facts_key` text NULL (43 b64u each), `attempt` uuid NULL, `refusals` int (0–3), `updated_at`, `restarted` bool (default false, `20261212055535_auto_merge_restarted`),
    `classed` bool (default false, `20261214104512_auto_merge_classed`, ADR-695 addendum of 2026-12-14: decided for a link whose setting is `inherit` while its task's mode is off),
    `dispatched` text NULL (43 b64u, `20261214182732_auto_merge_finished`, owner decision of 2026-12-14: the head key the hub ordered the start of the light checks for, once per head), `method` text NULL (`merge`, `squash`: the merge method of the open attempt), `readied` text NULL (43 b64u, same migration: the head key whose draft the hub ordered marked ready for review, once per head),
    `told_key` text NULL (same migration: the head key, a space and the waiting reason the task was last told of, kept apart from `reason` so a reason that becomes one to tell while it stays is told once per head; `checks_unread` is a reason of this column and the notice alone, and `_checks_unread` behind another reason says that it is told no more for the head),
    `ordered` uuid NULL (same migration, owner decision of 2026-12-15: the attempt the hub last ordered for the link, kept when the state lets the attempt go, so a later `merged` outcome of it ends the link and writes its audit row `merged` without a read of `audit`, ADR-1191 §6),
    `reason_detail` jsonb NULL (`20261215194512_auto_merge_read_reasons`, ADR-1316 P5: what the hub knows about a reason without facts of the head - `read_throttled`, `read_failed`, `not_tied`, `not_core`, `not_read_yet` - as `auto_merge_read_detail`, at most 1,024 bytes;
    with `constraints_unjudged` `{code, message}`, why the hub keeps no current merge constraints of the workgroup and what repairs it, ADR-1316 D-7; null with every other reason; `unread` stays allowed for a row a previous hub writes),
    `head_sha` text NULL (`20261215213012_core_pull_facts`, ADR-1316 P5: the head of the hub's own facts in the clear beside `head_key`, which the orders and notices name, CHECK 40 or 64 lower-case hex; null for a row a previous hub decided on a device's facts),
    `class_reason` text NULL (`20261216021500_auto_merge_class_reason`, ADR-1276: why the head is in no class of its repository while the row waits `not_eligible`: CHECK `unread`, `no_class` or `not_asked`), and the check of `reason` takes `not_eligible`;
    `handed` uuid NULL (`20261219082642_auto_merge_handed`, ADR-1660 §3: the attempt the hub handed to its merge executor; the link is handed while it equals `attempt`, so the device report reads it with the state);
    `untold` jsonb NULL (`20261228174507_auto_merge_untold`, amendment of 2026-12-28 to ADR-695 §10 point 9: the notice of an outcome the hub took in its own pass, kept until the next device report of the link hands it over as its `tell` and clears it, so it reaches the session exactly once;
    a newer outcome that report takes itself of the same or a higher rank drops it, and it keeps the link assigned only while its task is open);
    `noted` text[] NULL (`20261231064218_auto_merge_draft_holds`, ADR-695 addendum of 2026-12-31: the waiting reasons of the row's head that have their audit row, so the hub's own pass writes one row per head and reason without a read of `audit`, and the mark `outdated` while the hub's own pass shows a reason in place of an order taken back);
    it also holds `base_taken:<attempt>` after the hub's own merge of the base ended that attempt (ADR-1660 §4), until the row's head changes, so the link shows `outdated` and no refusal for it;
    CHECK `attempt` exactly while `merging`, then with both keys; CHECK `restarted` only while `merging`; CHECK `auto_merge_state_method` `method IS NULL OR method IN ('merge', 'squash')` - its values only, not the state, so the previous hub code may still write a row out of `merging` that kept its method after a rollback
  - Notes: the hub's decision of auto-merge of a link (ADR-695 §10 points 4 and 6, `agent_hub.automerge.store.decide`, on `POST /v1/device/pr-watch`): the first missing condition while `waiting`, the ordered `attempt` while `merging`, `merged` after the merge, `stopped` after three refusals of one head (`refusals` counts those of `head_key`, a new head resets them);
    a refusal of the hub's executor for the missing permission `workflows` counts nothing (`store.Outcome.workflows`), and neither do its attempts GitHub gave no clear answer to (`merging.requests.PASSING_ENDS`);
    a `stopped` row whose pull request has another head than `head_sha` is decided anew (`store.Link.moved`);
    `head_key` and `facts_key` are the hub's own keys since ADR-1316 P5 (`hubfacts.head_key`: the repository, the number and the head SHA hashed; `hubfacts.facts_key`: the hash of the facts it decided on), before it the device's opaque keys under the workgroup key (`04-crypto.md` §4.11);
    `facts_key` names the facts of the last ordered attempt (cleared when it was `outdated`) so the hub orders again only on new facts;
    after a refusal for the missing permission `workflows` it holds `store.LACKING_FACTS` instead, a key no facts ever have, so no facts of the same head order the row again, only a new head (Review 1 of #4187 at f012c1f7);
    this holds only where the hub watches that grant (`merging.policy.grant_watched`: the executor writes through the shared provider), else the facts of the attempt as after every refusal (Review 2 of #4187 at 515e2272, `store.Outcome.lacking`).
    It is cleared as well when the row waits with the key of its `ordered` attempt refused for the missing permission `workflows` before a kept verification that shows the GitHub App's installation granting `workflows: write`, whatever `reason` it shows (`agent_hub.automerge.granted`, ADR-1759 §3).
    The job `dfx_app.verify` does so at every pass, each account counted from the time of its own kept verification (`DfxAppProvider.granted_at`), with no memory of earlier passes: at most once per verification, since a cleared row no longer matches and its next attempt's refusal ends after that verification.
    That time is the moment before GitHub was asked for the installation's permissions, and such a refusal never stops the row, so it waits for a newer verification instead.
    A row still `merging` on such a request is cleared at the first pass after the hub took the refusal over.
    Index `auto_merge_state_ordered` (`wg_id`, `textcat('auto-', ordered::text)`) WHERE `ordered IS NOT NULL`: the link of an attempt by the key of the hub's request; it names no column a decision changes except `ordered`, so the decision's other writes stay HOT updates (`20261228225500_auto_merge_state_refused`).
    Written only when a value changes; a person's setting starts a `stopped` link afresh, and keeps the attempt of a `merging` link for the report only (`restarted`: never ordered again; its `merged` is taken, a refusal or an outdated attempt then starts the link afresh).
    An attempt no row is `merging` with any more is one the hub no longer awaits (`POST /v1/device/auto-merge-attempts`, `agent_hub.automerge.store.settled`)
- Table: `pr_involvement`
  - Columns: `id` uuid PK, `wg_id`, `epoch`, `tag` (43 b64u), `task_id` → `task` on delete cascade, `session_id` uuid NULL, `user_id` uuid NULL, `role` text (`created`, `adopted`, `pushed`, `rebased`, `resolved_conflicts`, `commented`, `reviewed`, `updated`, `merged`, `read`, `asked`), `sealed` text (379 b64u), `at`, `created_at`;
    CHECK exactly one of `session_id`, `user_id`, and `user_id` exactly for `asked`; indexes (`wg_id`, `epoch`, `tag`, `at`, `id`), (`task_id`) and, for one page of its tasks (LISTS-TOOK-PART, migration `20261227055625_pr_involvement_part`, built concurrently), (`wg_id`, `epoch`, `tag`, `task_id`, `at`) INCLUDE (`id`, `role`);
    for the numbers of its reviews (migration `20261229013500_pr_involvement_reviewed`, built concurrently), (`wg_id`, `epoch`, `tag`, `at`, `id`) INCLUDE (`task_id`, `session_id`) WHERE `role` is `reviewed`;
    for the sessions that made it (migration `20261229033300_pr_involvement_made`, built concurrently), (`wg_id`, `epoch`, `tag`, `at`, `id`) WHERE `role` is `created` or `adopted` and `session_id` is not null;
    for the session that pushed to it last (ADR-4487, migration `20261230123107_review1_implementer`, built concurrently), `pr_involvement_pushed` (`wg_id`, `epoch`, `tag`, `at`, `id`) WHERE `role` is `pushed`;
    for the job that takes in the pull requests the platform created (ADR-4675, migration `20261231064600_pr_involvement_created`, built concurrently), (`created_at`, `id`) WHERE `role` is `created` or `adopted`
  - Notes: who took part in a pull request (ADR-650, migration `0081_pr_involvement`): one row per succeeded operation that touched it - `id` the operation, `session_id` the acting session (a subagent's too), `at` the hub's end of the operation - or per person who asked a task to work on it (`asked`, `id` of the client).
    The tag and the sealed body are those of a link (`04-crypto.md` §4.11, §4.11a, bound to the row's task and origin); no foreign key to `pr_link`, so a pull request without a link is involved too.
    The role of an `adopted` row becomes `created` when its session registers the same operation again as the creation (`POST /v1/device/pr-involvement`); `hub.row_history` keeps the row before.
    Read with its link and the tasks' sessions by `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`
- Table: `pr_task_part` ([KONZEPT E-101](../KONZEPT.md#e-101), hub migration `20270102011538_pr_task_part`)
  - Columns: (`wg_id`,`epoch`,`tag`,`task_id`) PK, `at` timestamptz; index `pr_task_part_order` (`wg_id`,`epoch`,`tag`,`at`,`task_id`); the writer may only read it
  - Notes: the tasks that took part in a pull request, each with the time it last did: its newest row of `pr_involvement` or its `pr_link` (`agent_hub.contexts.took_part`).
    The deferred triggers `pr_involvement_task_part` and `pr_link_task_part` derive a part again at the commit of every change of the two, removals included, and are enabled always, so a restore fills it.
    History class `3c`, not exported.
- Table: `pr_part_total` (same migration)
  - Columns: (`wg_id`,`epoch`,`tag`) PK, `tasks` integer; the writer may only read it
  - Notes: the number of the rows of `pr_task_part` of a place, written by the same triggers, which lock its row first, so two commits for one place follow each other; a place without a task has no row.
    History class `3c`, not exported.
- Table: `pr_same_tag` ([KONZEPT E-101](../KONZEPT.md#e-101), hub migration `20270102100010_pr_same_part`)
  - Columns: (`wg_id`,`epoch`,`tag`) PK, `same_epoch` integer, `same_tag` text; index (`wg_id`,`same_epoch`,`same_tag`); the writer may not delete it
  - Notes: the tags devices named as one pull request with a link or an involvement row (`aliases`, `agent_hub.contexts.same`), whether a link stands under a tag or not, each with the one tag that stands for all of them.
    At most 1000 tags are one pull request; a naming that would pass that is left out.
    It decides nothing about a link and gives no reader a tag they did not name.
    History class `3c`, not exported: a device names the tags again with its next row, and until then the list has no total.
- Table: `pr_same_part` (same migration)
  - Columns: (`wg_id`,`epoch`,`tag`,`task_id`) PK, `at` timestamptz; index `pr_same_part_order` (`wg_id`,`epoch`,`tag`,`at`,`task_id`); the writer may only read it
  - Notes: what `pr_task_part` holds of one tag, for all tags of such a pull request together under the tag that stands for them, each task once with its newest time.
    The deferred triggers `pr_same_tag_settle` (a naming, the whole pull request) and `pr_task_part_same` (a part, its one task) derive it at the commit, both under the lock of the numbers of the places.
    History class `3c`, not exported.
- Table: `pr_same_total` (same migration)
  - Columns: (`wg_id`,`epoch`,`tag`) PK, `tasks` integer; the writer may only read it
  - Notes: the number of the rows of `pr_same_part` of such a pull request, written by the same triggers.
    History class `3c`, not exported.
- Table: `pr_fix_setting` **(new, ADR-1088)**
  - Columns: `pull_id` uuid PK (a `core_pull` ID, no foreign key), `org_id`, `setting` text (`on`, `off`), `set_by` uuid, `set_at`
  - Notes: a person's auto-fix setting of one pull request of the central state (ADR-1088 §7, hub migration `20261214082911_pr_auto_fix`, `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix`); a pull request without a row is `on`.
    Updated in place and never deleted (E-66); every overwrite is kept by `hub.keep_row()`.
- Table: `pr_fix` **(new, ADR-1088)**
  - Columns: `id` uuid PK, `pull_id` uuid (a `core_pull` ID, no foreign key), `org_id`, `task_id` NULL (see `pr_fix_task`), `head_sha`, `base_sha` (40 lower-case hex each), `base_ref`, `state` (`ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost`, `blocked`), `reason` NULL (`enums/auto-fix-reasons.json`), `priority` (1), `text` NULL (the instruction, at most 8000 characters),
    `session_id` NULL, `started_session_id` NULL, `error_code` NULL, `ordered_at`, `handed_at` NULL, `taken_at` NULL, `ended_at` NULL, `cleared_at` NULL, `notified_at` NULL, `checked_at` NULL, `settled_at` NULL;
    CHECK `pr_fix_reason`: a `blocked` row has a reason other than `undelivered`, a `lost` one none or `undelivered`, every other none; CHECK `pr_fix_task`: `task_id` is set but on a `blocked` row with reason `no_task` whose pull request names no owner or pusher task (ADR-1088 §3)
  - Keys: UNIQUE (`pull_id`, `head_sha`, `base_sha`) WHERE `cleared_at` IS NULL and not `blocked` (`pr_fix_once`), indexes (`pull_id`, `ordered_at` DESC), (`ordered_at`) WHERE open or taken, (`task_id`), (`task_id`) WHERE open or taken and `settled_at` IS NULL (`pr_fix_task_unsettled`, the read of the orders still fixing), (`session_id`) WHERE open
  - Notes: the hub's orders to fix a merge conflict of a core pull request as priority 1, and the conflicts it could not order (`blocked`), one row per occasion (ADR-1088 §4 to §8, `agent_hub.autofix.store`); `text`, `head_sha`, `base_sha` and `base_ref` are in the clear (04-crypto.md §7).
    `checked_at` is the sweep's last look at the order (it takes the one looked at longest ago first; a bump of `hub.keep_row()`, no row version), `settled_at` the time a taken order's turn was found ended without a refusal.
    An order ends by its state and is never deleted (E-66); every other overwrite is kept by `hub.keep_row()`.
- Table: `pr_fix_state` **(new, ADR-1088)**
  - Columns: `pull_id` uuid PK (a `core_pull` ID, no foreign key), `org_id`, `version` bigint (the `read_at` of the `core_pull` row decided on, in microseconds), `decided_at`
  - Notes: the lock row every writer of `pr_fix` takes first, after the pull request's advisory lock (ADR-1088 §4); `decided_at` moves with every decision and orders the sweep (§11); a row a writer created before any decision has version 0 and the epoch (never decided).
- Table: `pull_person_wait` **(new, ADR-1517 section 8)**
  - Columns: `pull_id` uuid PK, `org_id` uuid, `login` NULL (text, the GitHub login the former label named), `set_at`, `ended_at` NULL, `ended_by` uuid NULL (the person who ended it); CHECK `ended_at` and `ended_by` only together
  - Keys: PRIMARY KEY (`pull_id`), the ID of the row in `core_pull` or `pull_record_pull`; no foreign key, since it names a row of one of two tables
  - Notes: a pull request that waits for a person (hub migration `20261227120033_pull_person_wait`, `agent_hub.personwaits`), filled once from the labels the hub kept.
    A person ends it with the auto-merge setting `on` or `inherit`; the row stays with its end (a choice of this design), its earlier state in the row history.
- Table: `core_pull_order` **(new, ADR-1517)**
  - Columns: `id` uuid PK, `org_id`, `repo_id` → `core_repo`, `number`, `head_sha` (40 or 64 lower-case hex), `task_id` NULL (null exactly for `no_task`), `kind` (`notice`, `start`, `gave_up`, `waits`, `no_task`, `limit`, `unheard`),
    `session_id` NULL (this or `retired_session` is set exactly for `notice`, `start` and `unheard`, CHECK `core_pull_order_session_check`), `ordered_at`, `delivered_at` NULL, `delivered_by` NULL (both or neither, only on `notice` and `start`),
    `review2_model` NULL (only on `notice` and `start`, a model number of at most 64 characters, CHECK `core_pull_order_review2_model`), `refused` text[] NULL (CHECK `core_pull_order_refused`), `next_step` text NULL (CHECK `core_pull_order_next_step`), `silent_since` NULL (set exactly for `unheard`, CHECK `core_pull_order_silent_since`),
    `retired_at` NULL (only on `notice` and `start`, CHECK `core_pull_order_retired_at`), `retired_session` uuid NULL (only while `retired_at` is set and `session_id` and `delivered_at` are not, CHECK `core_pull_order_retired_session`)
  - Keys: UNIQUE (`repo_id`, `number`, `head_sha`, `kind`) WHERE `kind` IN (`gave_up`, `waits`, `no_task`) (`core_pull_order_once`), index (`repo_id`, `number`, `head_sha`, `kind`, `ordered_at` DESC) (`core_pull_order_head`), index (`session_id`, `ordered_at`) WHERE `delivered_at` IS NULL
  - Notes: the orders of the guard of open pull requests (ADR-1517, hub migrations `20261217203000_core_pull_orders` and `20261219185000_open_pull_counts`, `agent_hub.openpulls.store`): a notice to the responsible task's newest main session, a new main session of the task (each again after `REPEAT_AFTER`), or once per head the record that a session the hub started ended again.
    Once per head it also counts a pull request that waits for a person (`waits`) or has no responsible task (`no_task`).
    `review2_model` (hub migration `20261221221500_core_pull_order_review2`): the model the order's notice names for a new Review 2 of a head whose Review 2 names another model than the hub decides for its base (ADR-1882 decision 8 as amended on 2026-12-21); an order of the head with it marks that the head was told once.
    No such order is made for a Review 2 of the base's `review2_model` when a task of the pull request fell back to that model (ADR-1882 amendment of 2026-12-23, `hub.review2_fallback`), or when a task of the pull request cannot start the preferred model at all (ADR-1882 second amendment of 2026-12-23); for such a pull request the order names the base's `review2_model`.
    The same migration adds `core_review.blocks_merge` (see `core_review`), which the guard reads for a Review 2 with defects.
    `refused` (hub migration `20261228154800_core_pull_order_refused`): a mark, the first 16 bytes of a SHA-256 in the form of a UUIDv7 as 32 hex digits, of each refused row of the test runs with its reason (ADR-1517 section 9), never the row's name.
    It holds the rows refused when the order was made, and once its notice is delivered exactly those the handed text named or counted.
    A row without a mark in a start or a delivered notice of the head is told at once.
    `next_step` and the kinds `limit` and `unheard` (hub migration `20261231071500_core_pull_order_limit`, ADR-1517 section 10): the open step the order names (`agent_hub.openpulls.wakes.STEPS`), the record that the wakes are used up, and the record that the session's device took no notice since `silent_since`.
    `next_step` is `unknown` on an order of an own pull request made while the hub knew no open step, and null on every order older than the limit and on those of other authors: only an order with a value counts as a wake.
    The indexes (`task_id`, `ordered_at` DESC) WHERE `kind` = `limit` (`core_pull_order_limit`) and WHERE `kind` = `unheard` (`core_pull_order_unheard`) serve the attention record of the task.
    `retired_at` (hub migration `20270101090000_core_pull_order_retired`, ADR-1517 section 10): when the guard found that an order on offer no longer holds, because its step was done meanwhile, something runs, a person has the next step or another task became responsible for the pull request.
    Such an order is listed no more, and its audit row names the task it was made for.
    A `notice` with it woke nobody and counts as no wake (`agent_hub.openpulls.wakes.gone`), unless the device reports after all that it handed it: then `delivered_at` is set as well and it counts.
    A `start` with it always counts as a wake, handed or not, since its session ran; the comment of that migration speaks of a `notice` alone.
    `retired_session` (hub migration `20270101222500_core_pull_order_retired_session`): the session a retired order was for, moved there from `session_id`, by which every release of the hub finds the orders to list; such a late report moves it back.
    The device of the session reports a notice delivered (`agent_hub.notices.pull`); never deleted (E-66), every overwrite is kept by `hub.keep_row()`.
- Table: `core_pull_wait` **(new, ADR-1517 section 10)**
  - Columns: `pull_id` PK (the ID of a `core_pull` row, no foreign key), `org_id`, `head_sha` (40 or 64 lower-case hex), `awaited` text NULL (a word of `agent_hub.openpulls.wakes.STEPS`, the ID of the session or operation that has the step, or `free`), `since` NULL (set exactly with `awaited`), `outdated_since` NULL,
    `offered_seconds` integer, 0 by default (CHECK `core_pull_wait_offered`, never negative); writer grants SELECT, INSERT, UPDATE
  - Notes: what the next step of an own open pull request waits for at its head, and since when the guard sees it (hub migration `20261231071500_core_pull_order_limit`, `agent_hub.openpulls.wakes.seen`).
    While something is awaited, only another head, another awaited thing or the reopening of the pull request moves `since`; a push to the base moves neither.
    `awaited` is `free` (`wakes.FREE`) once a wait ended and nothing is awaited any more; `since` is then when a pass of the guard first saw that.
    A new notice, or the end of a time in which the stored next step was outdated, moves that `since` as well; another head does not, so `head_sha` may then name an older head.
    `awaited` is null only before the first wait and after the reopening of the pull request.
    `offered_seconds` (hub migration `20270101165900_core_pull_wait_offered`): how long the newest notice was on offer before `since`, at most 600 (`wakes.GUARD_AFTER`), so short waits do not start that time anew (`wakes.ordered` sets it to 0 with each new notice).
    The foreign key on `pull_id` was dropped (hub migration `20261231233500_core_pull_wait_reference`): its check locked the row of `core_pull` while the guard waited for the audit lock, and the registration of a review record takes the two the other way round.
    `outdated_since`: since when the passes of the guard see no `core_pull_shown` row of the pull request as it is now.
    Derived, written only when a pass sees something else than the one before, so a replaced row is not kept (§2.10, class `3c`) and no export carries it.
- Table: `core_pull_intent` **(new, ADR-1661)**
  - Columns: `id` uuid PK, `org_id`, `repo_id` → `core_repo`, `number`, `head_sha` (40 or 64 lower-case hex), `kind`
    (an intent of `agent_hub.prflow.plan`), `key` (64 lower-case hex), `mode` (`shadow`, `live` since hub migration
    `20261218193540_core_pull_intent_run`, or `hub` since hub migration `20261221230823_core_pull_intent_hub`: a
    `ready` the hub decided itself, WP-29b of ADR-1939), `detail` jsonb object of at most 1024 bytes, `recorded_at`
  - Keys: UNIQUE (`org_id`, `key`) (`core_pull_intent_key`), index (`repo_id`, `number`, `head_sha`, `recorded_at`); and on `core_pull` the indexes (`closed_at`, `repo_id`, `number`) WHERE `state` <> 'open' (`core_pull_ended`) and (`repo_id`, `number`) WHERE `state` = 'open' (`core_pull_open_number`), both of hub migration `20261218175406_core_pull_ended`
  - Notes: the intents the hub's pull request orchestration recorded (ADR-1661 step 2, hub migration `20261218175158_pr_flow_intent`, `agent_hub.prflow.store`): once per key, metadata only; a `shadow` intent is never carried out, a `live` one at most once by `agent_hub.prflow.live` (step 5),
    a `hub` one (a Ready, or the `draft_hold` that sets a head a push made ready back to draft) at most once by `agent_hub.prflow.ready` with the organization's `pull.lifecycle` writer of the coordinator role (`prflow.live.OrgWriters`).
    The writer only reads and inserts; never changed or deleted (E-66), a change of the owner is kept by `hub.keep_row()`.
    The kind `ci_approve`, the approval of a fork's held runs, since hub migration `20261219092435_core_pull_intent_approve` (ADR-1661 step 5).
    The index (`org_id`, `recorded_at` DESC, `id` DESC) (`core_pull_intent_org_recorded`, hub migration `20261219082502_core_pull_intent_org_recorded`) serves `GET /v1/orgs/{org}/pr-intents` (`agent_hub.prflow.view`).
    While the switch `records_decide` is on, a `ci_dispatch` or `ci_recover` carries the detail `records` = `true` and the mode `live`, and `agent_hub.prflow.dispatch` carries it out at most once through the coordinator role of the shared provider.
    The index (`recorded_at`, `id`) INCLUDE (`org_id`, `key`) WHERE `detail->>'records'` = 'true' (`core_pull_intent_start`, hub migration `20261224090006_core_pull_intent_start`) serves its pending read.
- Table: `core_pull_intent_run` **(new, ADR-1661)**
  - Columns: `id` uuid PK, `org_id`, `key` (the key of a `core_pull_intent` row, 64 lower-case hex), `outcome` (`claimed`, `done`, `stale`, `failed` or `refused:<code>`, the code of lower-case letters, digits and `_`), `ran_at`
  - Keys: UNIQUE (`org_id`, `key`, `outcome`) (`core_pull_intent_run_key`), UNIQUE (`org_id`, `key`) WHERE `outcome` <> `claimed` (`core_pull_intent_run_outcome`); and on `core_pull_intent` the index (`recorded_at`, `org_id`, `key`) (`core_pull_intent_recorded`, hub migration `20261218193541_core_pull_intent_recorded`)
  - Notes: the runs of the recorded GitHub writes of the hub's pull request orchestration (ADR-1661 step 5, hub migration `20261218193540_core_pull_intent_run`, `agent_hub.prflow.live`): at most one claim, committed before the GitHub call, and one outcome per intent, metadata only; an intent with a claim is never run again and counts as carried out at the time of its claim.
    The outcome `refused:unsent_<code>` names a claimed write that provably never left the hub; the planner records its next attempt as an intent of its own (#2801), and a Ready with it uses up no attempt (#3056).
    The outcome `refused:again_<code>` names one that may have reached GitHub and failed for a reason that passes by itself; at most three further attempts in a row follow it (#3056).
    The outcome `refused:limited_<code>` names a start of the light checks (detail `records`) that GitHub answered with its rate limit before it accepted any request of it, such as `refused:limited_github_403`; at most six further starts of one head, open cycle and reason follow such refusals (#3639), not counted among the 24 attempts of a write that was lost otherwise (#3643).
    A `403` for a missing permission is `refused:github_403`.
    The writer only reads and inserts; never changed or deleted (E-66), a change of the owner is kept by `hub.keep_row()`.
- Table: `core_head_light` **(new, #2915)**
  - Columns: (`repo_id` → `core_repo`, `head_sha` (40 or 64 lower-case hex)) PK, `org_id`, `number`, `workflows` text[] (the light workflows the entry stands for),
    `state` NULL (`pending`, `success`, `failure`, `error`), `description` NULL (fixed words, codes, workflow names and the time Review 1 was ordered or began, at most 140 characters), `target_url` NULL, `run_id` bigint NULL (the linked GitHub Actions run), `posted_at` NULL, `tries`, `next_at` NULL, `failure` NULL (a code)
  - Keys: index (`posted_at`) WHERE `state` = 'pending' AND `run_id` IS NOT NULL (`core_head_light_running`)
  - Notes: the entry `agent/light-checks` the job `prflow.ci_status` (`agent_hub.prflow.cistatus`) posted last on a head whose light checks the hub starts (hub migration `20261226132046_core_head_light`); the job posts only what differs from it.
    `failure` is the code of the last try that brought no entry, also `rate_limited` and `later` (no room in the shared budget), which leave `tries` and `next_at` as they are (#3766); such a row may have no `state` yet.
    `form` says whether the entry is a commit status (`status`, a head from before ADR-3794) or a check run of the App (`check_run`), and `check_run_id` bigint NULL is GitHub's ID of the latter (hub migration `20261228095911_core_run_check`).
    Never deleted (E-66), every overwrite but one of only its times and retry is kept by `hub.keep_row()`.
- Table: `core_run_check` **(new, ADR-3794)**
  - Columns: (`repo_id` → `core_repo`, `run_id` bigint) PK, `org_id`, `head_sha` (40 or 64 lower-case hex), `attempt` integer (the attempt it shows), `name` (the check run's name, at most 1024 bytes), `check_run_id` bigint NULL (GitHub's ID),
    `state` NULL (`in_progress`, `completed`), `conclusion` NULL (set exactly when `completed`), `posted_at` NULL (since when it says so), `tries`, `next_at` NULL, `failure` NULL (a code; `unclear:sending` from right before a creation until its answer)
  - Keys: index (`posted_at`) WHERE `state` = 'in_progress' (`core_run_check_open`); index (`repo_id`, `head_sha`, `name`, `check_run_id`) (`core_run_check_head`)
  - Notes: the check run with which the job `prflow.run_checks` (`agent_hub.prflow.runchecks`) shows a run started by `workflow_dispatch` on the page of its pull request (hub migration `20261228095911_core_run_check`); a display, never a verdict.
    Never deleted (E-66), every overwrite but one of only its times and retry is kept by `hub.keep_row()`.
- Table: `core_pull_awaited` **(new, ADR-4716 section 3)**
  - Columns: (`repo_id` → `core_repo`, `number`) PK, `org_id`, `head_sha`, `runs` jsonb (an array), `unordered` boolean, `at` (when the read began that wrote it)
  - Notes: the results of check runs the pull readers still wait for on the head of a pull request, because an answer of GitHub took them back (hub migration `20270102084109_core_pull_awaited`, `agent_hub.pulls.awaiting`).
    `runs` holds per run its workflow, name, GitHub ID, result, end, and whether GitHub listed it without a workflow; `unordered` says that a run was seen with two results whose ends have no order.
    The transaction that stores such an answer writes the row, and a reader that starts or takes the job over goes on from it.
    An empty array says that nothing is awaited; a row counts only for the head it names.
    Never deleted (E-66); an overwrite keeps no version.
- Table: `core_base_move` **(new, ADR-3826, fourth amendment)**
  - Columns: (`repo_id` → `core_repo`, `name` (a branch, at most 255 bytes)) PK, `org_id`, `moved` bigint (above 0), `moved_at` (the hub's time of that move)
  - Keys: index (`repo_id`, `moved`) (`core_base_move_newest`)
  - Notes: the newest move of each branch of a core repository, listed or not (hub migration `20261231205000_core_base_move`, `agent_hub.pulls.moves`).
    `20270102001000_core_base_move_repo` adds the foreign key, because it locks `core_repo` and so has to run after the lock step of its release.
    `moved` counts up over all branches of a repository, given under the lock of its heads, so it never goes back when a branch does.
    A delivered push writes it, also while the repository is not listed, and so does a head the reconciliation finds elsewhere.
    A read of the reader compares with it whether a branch moved after it asked GitHub.
    Never deleted (E-66); an overwrite keeps no version, since both columns only say how often the branch moved.

#### 2.4.3 Shared sessions (KOR-46, ADR-083)

- Table / column: `session.triggered_by` NULL
  - Content: the person whose instruction created the session: the author of the prompt a main session was created for, the triggering person of the `subagent.request` of a child
  - Notes: ID only; null for rows before KOR-46 or when unknown
- Table / column: `operation.handed_to` NULL, `operation.handed_object` NULL, `operation.handed_mib` NULL
  - Content: written until the ADR-631 addendum of 2026-12-12 only (nothing is handed since; the values stay, E-66):
    a `test.run` the hub handed to a device with room (migration `0105_handed_runs`, ADR-631 §8): that device, the `workspace` object of the copy and the RAM of the run's VM;
    the run is booked on the device while `accepted` and, once `executing`, until a heartbeat or connect of the device came 15 s after `started_at` (ADR-631 addendum 6), the device reports its steps, events and log for the session, and the copy is released (kept, `context_object.released_at`) at its end; `handed_to` → `device` on delete restrict (KONZEPT E-66)
  - Notes: set at the registration under the audit lock (`agent_hub.handover`)
- Table / column: `ci_handover`
  - Content: `id` uuid PK, `org_id`, `wg_id`, `task_id`, `session_id` → `session` on delete restrict (the owner's session), `source_id` / `target_id` → `device` on delete restrict, `object_id` (the `workspace` object), `memory_mib`, `state` CHECK in (`booked`,`running`,`ended`,`gone`), `cancel` NULL CHECK in (`superseded`,`closed`,`stopped`), `outcome` jsonb NULL (the metadata of the CI result:
    state, exit code, times, counts, log object, work VM; no output), `started_at` NULL (set when the target reports `running`; a started check is never taken back by its source, D-14), `created_at`, `updated_at` (migration `0105_handed_runs`, ADR-631 §8)
  - Notes: written until the ADR-631 addendum of 2026-12-12 only (nothing is handed since; the rows stay, E-66):
    a CI check a device short of room handed to a device with room; booked on the target while `booked` and, once `running`, until a heartbeat or connect of the target came 15 s after `started_at`; `handover.expire` ends one `booked` after 1 h or `running` without a report after 26 h as `gone`;
    a row is kept with its outcome after the check ended (KONZEPT E-66: the writer has no `DELETE`), and `ci_handovers_out` of the source lists it only while open or for an hour after it ended
- Table / column: `ci_placement`
  - Content: `id` uuid PK, `source_id` → `device` (the controller's device), `ticket` (the first 32 hex digits of the
    SHA-256 of the check's key and the run nonce of that run; unique with `source_id`), `session_id` → `session` (the session that bears the check's
    VM), `wg_id`, `epoch`, `cpus`, `memory_mib` NULL (until placed), `order_sealed` (at most 16 KiB), `target_id` NULL →
    `device` (null while `requested`), `refused` uuid[] (the devices that refused its VM before it existed), `state`
    (`requested`, `placed`, `running`, `ended`, `gone`; a `placed` or `running` row has its target, `placed_at` and
    `memory_mib`), `reason`, `cancel` (`superseded`, `closed`, `stopped`), `result_sealed` (at most
    32 KiB), `created_at`, `placed_at` NULL, `started_at`, `ended_at`; every foreign key on delete restrict (migration
    `20261222190103_ci_placement`)
  - Notes: ML-20 (spec 16 §18.1a, `agent_hub.ciplace`): a CI check the hub placed on a device with room because its
    controller's device had none; the request stores the row `requested`, the job `ciplace.place` places it
    (`ci_placement_open`: the rows each round reads); the order and the result are sealed under the workgroup key
    (04-crypto.md §4.11e) and never opened by the hub, so no code reaches it (E-67); an open placement counts in its
    target's occupancy (`ci_placement_target`); a row is kept after the check ended (E-66: the writer has no
    `DELETE`), and a change of its target, state, cancel, claim time, placement time or VM size (`started_at`,
    `placed_at` and `memory_mib`, since `20261223022051_ci_placement_history_started_at`) is kept in `row_history`
    (`ci_placement_history`); so is a change of `refused` since `20261230133000_hub_ci_controller`, as a check of the hub's own queue empties it when no other device takes it.
    Since migration `20261230133000_hub_ci_controller` a row may come from the hub's own queue: it has `check_id` → `ci_check`
    (unique), and `source_id`, `ticket`, `epoch`, `order_sealed` and `result_sealed` are null; its `result` jsonb (at most 2,000
    characters) is the state, the counts and the durations in plain.
    `priority` (0-2, default 2) orders the waiting rows.
    `waits` jsonb NULL (migration `20261231140000_ci_placement_waits`) says why a `requested` one has no device yet: `why` (`room`, `queue` or `busy`), `since`, and for `room` `devices` (device ID → the first point it fails on, a word without a figure) and `judged`.
    It is null until a round of the job kept a reason; a placement keeps `room` with its time and drops the others; it describes a wait that goes on, so `row_history` does not keep it.
    `task_id` uuid NULL (migration `20270101185500_ci_placement_task`) is the task of the head of its `check_id`, which never changes: the trigger `ci_placement_task` sets it with the insert of a row that names none.
    It is null for a check a device's controller handed over and for a row that had ended before the migration.
    Since migration `20270101205000_ci_placement_task_ended` the trigger sets it only for a row that has not ended, so a restore keeps such a null.
    `ci_placement_waiting` (`task_id`, `priority`, `created_at`, `id`) WHERE `state` = 'requested' AND `task_id` IS NOT NULL (hub migration `20270101185600_ci_placement_waiting`, built concurrently): the checks of a task that wait for a device, in the order of the queue (`agent_hub.cicontrol.waits`)
- Table: `ci_controller` (migration `20261230133000_hub_ci_controller`, [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) P11a)
  - Columns: `id` PK (always 1), `heard_at`, `seen_at`, `leads` (default false)
  - Notes: when the CI controller of a platform device last asked for its starts (`GET /v1/device/ci-starts`), written at most once a minute; an organization's own device is not counted.
    The hub coordinates the checks itself (`leads`) once it was silent for 5 minutes (`agent_hub.cicontrol.lead`); the row begins with the time of the migration.
    `seen_at` is when the hub last looked while it waited: time in which the hub was down itself is no silence.
    A momentary state: not in the export
- Table: `ci_head` (same migration)
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `number`, `head_sha`, `base`, `digest` (12 hex: the definition `.agent/ci.json` of the base), `wg_id`, `task_id`, `session_id` → `session` (who bears the checks),
    `priority` (0 a release, 1 a repair of the base branch, 2 every other), `invalid` NULL (why the definition does not fit), `state` (`open`, `ended`), `reason` NULL (`superseded`, `closed`, `definition`; exactly when `ended`),
    `posted` NULL (the aggregate status last written to GitHub), `post_after`, `settled_at` NULL, `created_at`, `ended_at` NULL,
    `basis` NULL (`pull_request`, `repository_task`: the ground the head was taken on, which each of its audit rows `ci.job` names; NULL for a head from before hub migration `20270101171500_ci_head_basis`),
    and since migration `20270101124500_ci_check_base` `base_sha` NULL (the merge base of the head with its base branch, read by `pulls.ready`; emptied when a check of the head is started again)
  - Keys: UNIQUE (`repo_id`, `number`) WHERE `state` = 'open'; index (`post_after`, `id`) WHERE `settled_at` IS NULL;
    `ci_head_open_task` (`task_id`) WHERE `state` = 'open' (hub migration `20270101145500_ci_head_open_task`, built concurrently): the open heads of a task; the hub read its checks that wait for a device by it before migration `20270101185600_ci_placement_waiting`, and no statement needs it since
  - Notes: a head of a pull request whose checks the hub runs under one definition; never deleted (E-66), an overwritten row is kept in `row_history`
- Table: `ci_check` (same migration)
  - Columns: `id` PK, `head_id` → `ci_head`, `org_id`, `name`, `place` (its place among the light checks of the definition), `command`, `cwd`, `cpus`, `timeout_seconds`, `n` (the run of this name, the newest counts), `attempt`, `held` (it waits for the Review 1),
    `state` (`queued`, `running`, `passed`, `failed`, `timed_out`, `cancelled`, `error`), `reason` NULL, `not_before`, `counts` jsonb NULL, `exit_code` NULL, `duration_ms` NULL, `url` NULL with `url_at` (GitHub's short-lived download link of the head, emptied when the check ends), `posted` NULL,
    `created_at`, `started_at` NULL, `ended_at` NULL, and since migration `20270101124500_ci_check_base` `base_url` NULL (the short-lived download link of the head's merge base, emptied with `url`)
  - Keys: UNIQUE (`head_id`, `name`, `n`); index (`head_id`) WHERE `state` is `queued` or `running`
  - Notes: one run of a check in the hub's queue.
    `command` is the text of the definition on the base branch, never of the head; the output of the check stays with the device and the task and never reaches this table (E-67).
    Never deleted (E-66); an overwritten row is kept in `row_history` without its links
- Table: `ci_report` (migration `20261230184500_hub_ci_report`, [ADR-4550](../adr/4550-the-ci-controllers-checks-show-as-running.md))
  - Columns: `id` PK, `head_id` → `ci_head`, `org_id`, `name` (`agent/<check>` or `agent/ci`), `n` (the check run of this name on the head, the newest counts), `check_run_id` NULL (GitHub's ID), `phase` (`queued`, `in_progress`, `completed`),
    `said` (state and text GitHub shows), `asked_at`, `ended_at` NULL, `failure` NULL (a code: why a creation gave no ID, or awaits its answer)
  - Keys: UNIQUE (`head_id`, `name`, `n`); index (`check_run_id`) WHERE it is not null
  - Notes: one check run of the App the hub's CI controller created for a head (`agent_hub.cicontrol.checkruns`).
    The row is stored before the request goes out, so a hub that stops in between makes none twice.
    Never deleted (E-66); an overwritten row is kept in `row_history`, but for a creation that is only sent again
- Table: `ci_creation` (migration `20261231083000_ci_creation`, [ADR-4550](../adr/4550-the-ci-controllers-checks-show-as-running.md), amendment 2)
  - Columns: `id` PK (the controller's own ID of the creation), `org_id` (for which the device serves the repository), `device_id` → `device` (the one that asked last), `repo` (`owner/name`, lower case), `head_sha`, `name` (`agent/<check>`, `agent/ci` or `agent/migrations`), `sent_at`,
    `attempts`, `attempted_at` (when the hub first heard of the newest attempt), `sent` NULL (what that attempt said), `granted` (how often it may be sent), `reason` NULL (`absent`, `unproven`: why the last one was granted),
    `unproven` (the reports a creation without a proof was granted for; the last one, while it is not spent, is that of the open grant)
  - Keys: CHECK `granted` >= `attempts`
  - Notes: one check run creation of a device's CI controller whose answer never came (`agent_hub.ghmirror.cireports`).
    The hub alone authorizes another attempt: any number of times once its record proves that no check run exists, and once per row and report without a proof (`unproven`).
    Only a device that serves the repository gets a row; one of the same organization takes over the row of another, as after a new enrollment.
    Never deleted (E-66); every overwritten row is kept in `row_history`
- Table: `ci_wait` (migration `20261230110000_measuring_capacity_bound`)
  - Columns: (`source_id` → `device` on delete cascade, `wg_id`, `cpus` 1-64) PK, `asked_at`
  - Notes: the CI checks the hub had room for on no device (`POST /v1/device/ci-placements/room`): the controller's device, the workgroup, the size of the VM and when the hub last answered no.
    Every further such answer renews `asked_at`; a row older than 60 seconds counts for nothing, so the measuring VMs beyond the guaranteed share let waiting checks go first (ADR-2852, `agent_hub.measuring.precedence`).
    A momentary state: no history and not in the export.
- Table / column: `operation.triggered_by` NULL
  - Content: the person whose instruction the operation follows from (the runner's stamp of ADR-070; for a typed turn the attached writer, a guess - none for a typed `subagent.request` or `subagent.instruct`, whose person a child would take over, ADR-636 point 5, ADR-631 §7), for the audit only:
    it decides no right (KONZEPT E-72, ADR-636), and one that names no active member of the organization leaves the audit without a person
  - Notes: `actor_id` stays the task owner, whose access the operation uses
- Table / column: `charge.triggered_by` NULL, `charge_person_daily`
  - Content: the person of a consumption item (`usage`/`runtime`) and the daily sum per organization, person (null = unattributed) and kind
  - Notes: IDs and amounts only ([A4](../KONZEPT.md#a-4)); booking to the organization unchanged
- Table / column: `prompt_withdrawal`
  - Content: `event_id` PK (a `prompt` event), `task_id`, `requested_by`, `requested_at`, `withdrawn_at` NULL
  - Notes: `withdrawn_at` set at once for a session without device, else when the device reports `session.prompt_withdrawn`; withdrawn prompts leave the routing

#### 2.4.4 Main agents (KOR-52, ADR-095)

Migration `0037_main_agents`: `task_counter` (`org_id` PK, `last` bigint) and `task.number` (assigned by the BEFORE
INSERT trigger `task_number`, existing tasks numbered per organization by `created_at`, `id`); `session.agent_path`
text NULL (CHECK the form of `contracts/api/objects.json#/$defs/agent_path`, NULL exactly for depth 0; set by the
BEFORE INSERT trigger `session_agent_path`: depth 1 = the next ordinal among the task's depth-1 sessions, deeper =
the parent's path, a dot and the next ordinal among the parent's children; UNIQUE (`task_id`,`agent_path`); existing
children numbered by `created_at`, `id`); the partial index `task_open_owner` (`org_id`,`owner_id`,
`last_activity_at` DESC,`id` DESC) WHERE `state` <> `closed`; the partial index `task_wg_closed` (`wg_id`,`closed_at`)
WHERE `closed_at` IS NOT NULL (ADR-1191, #2892, built concurrently, hub migration `20261226121500_task_wg_closed`): the
closed tasks of a workgroup by their close, for the start tree; the partial index `task_wg_open` (`wg_id`,
`last_activity_at` DESC,`id` DESC) WHERE `state` <> `closed` (ADR-1191, #2892, built concurrently, hub migration
`20261226231800_task_wg_open`): the open tasks of a workgroup in the order of that list; the partial index `task_active` (`id`) WHERE `state` in
(`scheduling`,`starting`,`working`,`pending`,`unknown`) (ADR-4759, built concurrently, hub migration
`20261231131418_task_active`, which drops its predecessor `task_working`): the tasks that work, wait or are unknown, for the passes of the hosted orchestrators, the comparison of the operations' job and the continuation of a refused turn; the index `task_org_activity`
(`org_id`,`last_activity_at` DESC,`id` DESC) INCLUDE (`wg_id`) (ADR-1191, #2831, built concurrently, hub migration
`20261227014220_task_org_activity`): the tasks of an organization in the order of its list, with the extended statistics `task_org_wg`
(`org_id`,`wg_id`; #3288, hub migration `20261227150400_task_list_statistics`); the indexes `task_wg_activity` (`wg_id`,`last_activity_at` DESC,
`id` DESC) INCLUDE (`number`,`urgency`,`created_at`,`closed_at`) and `task_wg_urgency` (`wg_id`, the rank of `urgency` DESC,
`last_activity_at` DESC,`id` DESC) (ADR-1191, #4177, built concurrently, hub migration `20261229013000_task_list_orders`): the tasks of a
workgroup in the orders of its list; `audit.on_behalf_of` uuid NULL
and the actor kinds `main_agent`, `subagent`.

#### 2.4.5 Attachments of prompts (ATT-01, ADR-109)

- Table: `attachment_object`
  - Columns: `id` uuid PK (UUIDv7 chosen by the uploading browser), `org_id`, `wg_id` (no foreign key: `wg` is a projection of the log), `author_id` (the uploading user), `state` CHECK in (`uploading`,`complete`), `chunks`, `size` (sealed bytes stored so far), `digest` NULL, `created_at`, `updated_at` (last chunk), `completed_at` NULL; indexes on `org_id` and on `updated_at` of uploads
  - Notes: `complete` ⇔ `completed_at` and `digest` set.
    Only complete objects are read.
    Migration `0045_attachments`; uploads without a chunk for 6 h are moved into `attachment_object_removed` / `attachment_chunk_removed` by the job `attachments.expire` (E-66, §2.10); the quota `AGENT_HUB_ATTACHMENT_ORG_BYTES` sums every object of the org.
    File name, media type and the prompt that names the object are never stored here (they are inside the prompt's ciphertext)
- Table: `attachment_chunk`
  - Columns: (`object_id` → `attachment_object` on delete cascade, `chunk_index`) PK, `ct` bytea (sealed chunk, `04-crypto.md` §4.14), `sha256` bytea
  - Notes: ciphertext only; inside the transactional backup

#### 2.4.6 Workflows, statuses and resolutions (WM-02, ADR-906 §1)

Migration `20261211180655_workflows`.
IDs, codes, positions and times only; every name is a sealed event of the
organization (`workflow.profile`, `resolution.profile`).
An organization, user or topic ID has no foreign key (an
organization and a user as on `task`; a topic is the `ref` of an event).
Nothing is deleted: the writer role has
`SELECT`, `INSERT`, `UPDATE` on the five tables, and every overwritten value is kept (§2.10).

- Table: `workflow`
  - Columns: `id` uuid PK (UUIDv7 chosen by the client), `org_id` uuid NOT NULL, `version` integer NOT NULL DEFAULT 1 CHECK ≥ 1, `created_by` uuid NOT NULL, `created_at` timestamptz NOT NULL, `archived_at` timestamptz NULL, `archived_by` uuid NULL; CHECK `workflow_archived` (both archive columns set or both NULL); index `workflow_org` (`org_id`, `id` DESC)
  - Notes: a workflow of an organization; `version` rises with every change and is the `expected_version` of the next write; at most 50 live and 200 stored per organization
- Table: `workflow_status`
  - Columns: `id` uuid PK, `workflow_id` uuid NOT NULL FK `workflow`, `org_id` uuid NOT NULL, `category` text NOT NULL CHECK in (`todo`,`inProgress`,`completed`), `position` integer NOT NULL CHECK ≥ 0, `category_default` boolean NOT NULL DEFAULT false, `archived_at` timestamptz NULL, `archived_by` uuid NULL (who archived it),
    `move_to` uuid NULL FK `workflow_status` (the status that takes over its tasks; NULL: the default status of its category; both cleared when the archive is taken back); CHECK `workflow_status_default_live` (a default status is not archived); unique index `workflow_status_default` (`workflow_id`, `category`) WHERE `category_default`;
    index `workflow_status_workflow` (`workflow_id`, `position`, `id`)
  - Notes: a status of a workflow; `category` and `category_default` are set once; exactly one default status per category; at most 30 live and 100 stored per workflow
- Table: `workflow_transition`
  - Columns: `id` uuid PK, `workflow_id` uuid NOT NULL FK `workflow`, `org_id` uuid NOT NULL, `from_status_id` uuid NULL FK `workflow_status` (NULL: from every status), `to_status_id` uuid NOT NULL FK `workflow_status`, `conditions` jsonb NOT NULL DEFAULT `'[]'` CHECK array (condition codes), `position` integer NOT NULL CHECK ≥ 0, `archived_at` timestamptz NULL;
    unique index `workflow_transition_pair` (`workflow_id`, COALESCE(`from_status_id`, the nil UUID), `to_status_id`) WHERE `archived_at` IS NULL; index `workflow_transition_workflow` (`workflow_id`, `position`, `id`)
  - Notes: a transition of a workflow; its two ends are set once; one live transition per pair; at most 200 live and 400 stored per workflow
- Table: `resolution`
  - Columns: `id` uuid PK (UUIDv7 chosen by the client), `org_id` uuid NOT NULL, `position` integer NOT NULL CHECK ≥ 0, `created_by` uuid NOT NULL, `created_at` timestamptz NOT NULL, `archived_at` timestamptz NULL; index `resolution_org` (`org_id`, `position`, `id`)
  - Notes: a resolution of an organization; the built-in resolution has no row; at most 20 live and 100 stored per organization
- Table: `topic_workflow`
  - Columns: `topic_id` uuid PK, `org_id` uuid NOT NULL, `workflow_id` uuid NULL FK `workflow`, `mapping` jsonb NOT NULL DEFAULT `'{}'` CHECK object (the mapping of the last change: status of the former workflow → status of the new one or null, by which the job `workflows.moves` finishes the move), `updated_by` uuid NOT NULL, `updated_at` timestamptz NOT NULL;
    index `topic_workflow_use` (`org_id`, `workflow_id`, `topic_id` DESC)
  - Notes: the workflow a topic uses; a topic without a row, or with `workflow_id` NULL, uses the built-in default workflow, which has no rows

`task` gains three columns: `status_id` uuid NULL FK `workflow_status` - the own status of the task in the workflow
of its topic, NULL the default status of the category `status`, its one stored form (index `task_status_id`
(`status_id`) WHERE `status_id` IS NOT NULL) -, `resolution_id` uuid NULL FK `resolution` - NULL on a completed task
is the built-in resolution, on any other task none - and `status_at` timestamptz NOT NULL, the time of the last
status change.
The migration fills `status_at` of the existing rows with the time of the task's newest audit row of a
status change (`task.close`, or `task.fields` with a status), else `closed_at`, else `created_at`; no other value of
an existing row changes, so every existing task is in the default status of its category.

The trigger `task_workflow_status` (BEFORE INSERT OR UPDATE on `task`, function `hub.task_workflow_status()`) keeps
the row valid for every writer - this release, the previous hub code and whatever the feature switch says (ADR-906
§12, invariants 6 and 10) - and only repairs the row as it would be stored: on an insert and whenever the category,
`status_id` or `topic_id` differs from the old row, a `status_id` that is not a live, non-default status of the
task's category in the workflow of its topic becomes NULL; `resolution_id` becomes NULL when the task is not
completed; `status_at` is `created_at` on an insert that names none, and on a change of the category or of
`status_id` that the statement did not time itself the `state_at` of a statement that changes the state, else the
time of the transaction.

#### 2.4.7 Issue types, the hierarchy and keys (WM-03, ADR-906 §2)

Migration `20261212172315_issue_types` (`-- requires: 20261211180655_workflows`).
IDs, codes, numbers and times only;
the name of an own type and the key prefix of a topic are sealed events of the organization (`type.profile`,
`topic.key`).
An organization, user or topic ID has no foreign key (as in §2.4.6).
Nothing is deleted: the writer role
has `SELECT`, `INSERT`, `UPDATE` on the four tables, and every overwritten value is kept (§2.10).

- Table: `issue_type`
  - Columns: `id` uuid PK (UUIDv7 chosen by the client), `org_id` uuid NOT NULL, `level` text NOT NULL CHECK in (`epic`,`standard`,`subtask`), `icon` text NOT NULL CHECK in the closed list of icon codes (`agent_hub.workitems.codes.ICONS`, `issue_icon` of `contracts/common.json`), `color` text NULL CHECK in the eight label colours, `created_by` uuid NOT NULL, `created_at` timestamptz NOT NULL,
    `archived_at` timestamptz NULL; index `issue_type_org` (`org_id`, `id` DESC)
  - Notes: an own issue type of an organization; `level` is set once; an archived type stays on its tasks and is offered no more; at most 50 live and 100 stored per organization
- Table: `topic_type`
  - Columns: `id` uuid PK (the hub's), `topic_id` uuid NOT NULL, `org_id` uuid NOT NULL, `issue_type` text NOT NULL CHECK in (`epic`,`story`,`task`,`bug`,`subtask`,`custom`), `type_id` uuid NULL FK `issue_type`, `position` integer NOT NULL CHECK ≥ 0, `hidden_at` timestamptz NULL; CHECK `topic_type_custom` (`type_id` set exactly for `custom`);
    unique index `topic_type_one` (`topic_id`, `issue_type`, COALESCE(`type_id`, the nil UUID)); index `topic_type_topic` (`topic_id`, `position`, `id`)
  - Notes: the types a topic offers, in their order; a topic without rows offers the five built-in types; a type taken out of the offer is hidden, never removed; at most 105 rows per topic (one per built-in and stored own type)
- Table: `topic_type_list` (migration `20261223132236_topic_type_list_version`, `-- requires: 20261212172315_issue_types`)
  - Columns: `topic_id` uuid NOT NULL, `org_id` uuid NOT NULL, `version` integer NOT NULL CHECK 1 to 2147483647, `xact` bigint NOT NULL (the transaction that counted last, `txid_current()`); PRIMARY KEY (`org_id`, `topic_id`)
  - Notes: the version of a topic's list, which `PUT …/topics/{topic}/types` compares with `expected_version`; no row: version 0, no list.
    A topic ref is unique only within its organization (ADR-906 §1), so the version is kept, read and counted per organization and topic: two organizations with the same ref hold two versions.
    The trigger `topic_type_list_version` (AFTER INSERT OR UPDATE on `topic_type`, for each row) counts it once per transaction that writes the list, whoever writes it - also the previous hub code during a rollout -; the migration installs the trigger first and then counts each list stored before it once (version 1).
    At 2147483647 the trigger keeps the version instead of counting past it, so no writer fails on the counter; the hub refuses a write that would change such a list (`409 conflict` `version_exhausted`).
    A cursor: it only grows, its history is the audit rows `topic.types`; a backup carries it after `topic_type` with `xact` 0, and a restore replaces the rows the trigger counts while it inserts the lists by the exported versions, so a restored list keeps its version (§2.10)
- Table: `topic_key_counter`
  - Columns: `topic_id` uuid PK, `org_id` uuid NOT NULL, `last` bigint NOT NULL DEFAULT 0 CHECK 0 to 999999999, `adopted` integer NOT NULL DEFAULT 0 CHECK ≥ 0, `started_by` uuid NOT NULL, `started_at` timestamptz NOT NULL; index `topic_key_counter_org` (`org_id`, `topic_id` DESC)
  - Notes: exists from the start of a topic's keys; `last` is the highest number given, `adopted` the number of tasks the start named with their numbers; a cursor, its history is `task_key`
- Table: `task_key`
  - Columns: (`topic_id`, `number`) PK, `number` bigint NOT NULL CHECK 1 to 999999999 (the highest key number, `KEY_NUMBER_MAX`), `task_id` uuid NOT NULL FK `task`, `org_id` uuid NOT NULL, `assigned_at` timestamptz NOT NULL, `ended_at` timestamptz NULL; unique index `task_key_open` (`task_id`) WHERE `ended_at` IS NULL; index `task_key_task` (`task_id`, `assigned_at`)
  - Notes: every key number a task was given in a topic; a number is never given twice; a task that leaves the topic ends its key, which keeps resolving to it

Migration `20261223193552_topic_per_org` (`-- requires: 20261214072649_boards`; ADR-906 §1, "A topic's identity"): a topic ref is unique only within its organization, so a topic's rows are keyed by organization and topic, in one cut.
`topic_workflow` gets the primary key (`org_id`, `topic_id`), `topic_key_counter` (`org_id`, `topic_id`), `task_key` (`org_id`, `topic_id`, `number`), and the unique index `topic_type_one` becomes (`org_id`, `topic_id`, `issue_type`, COALESCE(`type_id`, the nil UUID)).
`board` gets the index `board_org_topic` (`org_id`, `topic_id`, `position`, `id`).
The trigger functions `task_workflow_status` and `task_key_assign` and the function `board_status_key` read the topic's row of the task's or status's own organization.
Before a key changes, the migration counts the rows more than one organization shares under the old keys: the rows of a ref whose rows in these four tables belong to more than one organization, and a row naming another organization's workflow or status (`topic_workflow`), own type (`topic_type`) or status (a task, a live row of `board_column_status`).
If it finds one, it fails with SQLSTATE `HM001` and a message naming each such table and its count (`failed migrate: <message>`, §6), and its transaction changes nothing; otherwise it changes no row.
Migration `20261224022723_topic_per_org_indexes` (`-- requires: 20261223193552_topic_per_org`, built concurrently)
gives `task` the indexes `task_org_topic_status` (`org_id`, `topic_id`, `status_id`, `status`, `rank`) INCLUDE
(`wg_id`) and `task_org_topic_rank` (`org_id`, `topic_id`, `rank`), both WHERE `topic_id` IS NOT NULL: a board reads
the tasks of its topic in its own organization by them (the cards of a column by the statuses that stand in it, the
first cards of each column by rank).

`task` gains four columns: `issue_type` text NOT NULL DEFAULT `'task'` CHECK in the six codes (every existing task is
a Task, by the column's default, without a rewrite of its row), `type_id` uuid NULL FK `issue_type` (CHECK
`task_type_custom`: set exactly for `custom`; index `task_type_id` WHERE NOT NULL), `parent_id` uuid NULL FK `task`
(index `task_parent` (`parent_id`, `created_at` DESC, `id` DESC) WHERE NOT NULL) and `color` text NULL CHECK in the
eight label colours.
The epic of a task is derived when its row is read (`epic_id`, ADR-906 §2: its parent when that
is of level epic, for a sub-task its parent's parent) and stored nowhere.
The function `hub.task_level(issue_type,
type_id)` answers the level of a type (EXECUTE for the writer).

Three triggers keep the rows valid for every writer - this release, the previous hub code and whatever the feature
switch says (ADR-906 §12, invariants 6 and 10):

- `task_tree` (BEFORE INSERT OR UPDATE OF `parent_id`, `issue_type`, `type_id`, `topic_id`, `wg_id`, `color`) refuses
  (`check_violation`, constraint `task_tree_workgroup` or `task_tree_level`) a parent of another workgroup, a parent
  that is not exactly one level above, a sub-task without a parent and a level change of a task with children; it
  repairs a sub-task's topic to its parent's and clears `color` on a task that is no epic.
  A parent the same statement
  inserts later (the restore of a backup) is checked by the foreign key at the end of the statement.
- `task_subtask_topic` (AFTER UPDATE OF `topic_id`) gives the sub-tasks of a moved task its topic, unless the
  transaction names the moved task in the setting `hub.subtask_follow`: the fields route sets it, records the follow in
  `task_follow` (below) and leaves the sub-tasks to the job `workitems.follow` (inventory V39, migration
  `20261222125420_task_follow`); every other writer - the previous hub code, a session of the owner - moves them in its
  update as before.
- `task_key_assign` (AFTER INSERT OR UPDATE OF `topic_id`, acting when a task enters or leaves a topic) takes the
  organization's advisory lock of its keys (`agent_hub.workitems.store.KEY_LOCK`, which every start of keys takes
  first), ends the task's open key of another topic and, when the new topic has a counter, gives the next number; a
  counter that reached 999999999 refuses the task (`check_violation`, constraint `task_key_exhausted`) instead of
  numbering it beyond or leaving it without a key.

The history triggers `issue_type_history`, `topic_type_history`, `task_key_history` and `task_history_tree` (watching
`issue_type`, `type_id`, `parent_id`, `color`, `topic_id` of `task`) keep every overwritten value (§2.10).

#### 2.4.8 Work logs and time estimates (WM-16b, ADR-906 §9)

Migration `20261214072516_work_logs` (`-- requires: 20261212172315_issue_types`).
IDs, numbers of seconds and times
only; the note of a work log is the sealed workgroup event `task.worklog` (`ref` = the log's ID, 04-crypto.md §7).
An
organization, task or user ID has no foreign key (as in §2.4.6).
Nothing is deleted: the writer role has `SELECT`,
`INSERT`, `UPDATE` on `work_log`, and its trigger allows only the void.

- Table: `work_log`
  - Columns: `id` uuid PK (UUIDv7 chosen by the client), `org_id` uuid NOT NULL, `task_id` uuid NOT NULL, `user_id` uuid NOT NULL (whose work), `started_at` timestamptz NOT NULL, `seconds` integer NOT NULL CHECK `work_log_seconds` 60 to 604800, `created_at` timestamptz NOT NULL, `created_by` uuid NOT NULL, `voided_at` timestamptz NULL, `voided_by` uuid NULL, `replaces_id` uuid NULL FK `work_log`;
    CHECK `work_log_voided` (`voided_at` and `voided_by` set together), CHECK `work_log_void_after` (`voided_at` ≥ `created_at`), CHECK `work_log_not_itself` (`replaces_id` ≠ `id`); index `work_log_list` (`task_id`, `created_at` DESC, `id` DESC); index `work_log_live` (`task_id`) INCLUDE (`seconds`) WHERE `voided_at` IS NULL; unique index `work_log_replaces` (`replaces_id`) WHERE NOT NULL
  - Notes: a log of work on a task: who, from when, how long, written by whom and when.
    Never changed and never deleted: a correction voids it (`voided_at`, `voided_by`, once), an edit adds the log that names it in `replaces_id` (at most one per log); the trigger `work_log_kept` (BEFORE UPDATE OR DELETE, `ENABLE ALWAYS`) refuses every other change, for every writer.
    No workgroup column: a log belongs to its task, whose workgroup never changes (ADR-906 §12 invariant 3).
    The time spent on a task is the sum of its live logs (`voided_at` IS NULL), kept on the task's row as
    `task.spent_seconds` by the triggers `work_log_spent` and `work_log_spent_void` (below).
    At most 2000 live logs per task (the route, under the task's row lock)

`task` gains two columns: `estimate_seconds` integer NULL CHECK `task_estimate_seconds` 0 to 999999999 (the original
estimate) and `remaining_seconds` integer NULL CHECK `task_remaining_seconds` 0 to 999999999 (the remaining estimate);
NULL is no estimate, which every existing task takes without a rewrite of its row. 999999999 is
`agent_hub.worklogs.store.ESTIMATE_MAX`, the one bound of the route, the contract `estimate_seconds` and the agent
tool.
Sums cannot overflow: a task's time spent is at most 2000 × 604800 = 1209600000 seconds, the sums over the at
most 500 children of a parent stay below 2^53, and PostgreSQL sums an integer column as bigint.
The history trigger
`task_history_time` (watching `estimate_seconds`, `remaining_seconds`) keeps every overwritten estimate (§2.10),
whichever writer overwrites it - the fields route, a work log that lowers the remaining estimate or a void that sets
it.
The previous hub code names neither column nor the table (ADR-906 §12 invariant 6).

`task.spent_seconds` integer NOT NULL DEFAULT 0 (migration `20261222131500_task_spent_seconds`, ADR-1191) is the
task's time spent: the sum of the `seconds` of its live logs.
The statement triggers `work_log_spent` (AFTER INSERT ON `work_log`, transition table of the new rows) and
`work_log_spent_void` (AFTER UPDATE, transition tables of the old and new rows), both enabled always, add the seconds
of the live logs a statement inserts and subtract them on their void, for every writer.
Each updates each task whose sum changes, once, in the order of the task IDs, with the sum of its rows, under the
task's row lock the work-log routes already hold; a task whose sum stays is not touched and takes no lock.
During a restore (`agent_hub.restoring`) they do nothing, because the task rows come with the exported value.
The rows (`time.spent`), the query field `time_spent` and the sums `time_children` and `time_total` read the column,
so neither a tree over `time_spent` nor a sum costs a lookup in `work_log` per task.
At most 1209600000, so an integer holds it.
The migration backfilled it in sixteen statements by the last hex digit of the task ID; no history trigger watches it.

#### 2.4.9 The rank and the boards (WM-05, ADR-906 §3)

Migration `20261214072649_boards` (`-- requires: 20261211180655_workflows`, `20261212172315_issue_types`).
IDs, codes,
numbers, times and the rank only - the rank hub-internal, read by no client -; the names of a board and its columns
and its quick filters are the sealed event `board.profile` of the organization.
An organization, user or topic ID has no foreign key (as in §2.4.6).
Nothing is
deleted: the writer role has `SELECT`, `INSERT`, `UPDATE` on the three tables, and every overwritten value is kept
(§2.10).

- Table: `board`
  - Columns: `id` uuid PK (UUIDv7 chosen by the client), `org_id` uuid NOT NULL, `topic_id` uuid NOT NULL, `mode` text NOT NULL CHECK in (`scrum`,`kanban`), `swimlane` text NOT NULL CHECK in (`none`,`assignee`,`epic`,`urgency`), `position` integer NOT NULL CHECK ≥ 0, `version` integer NOT NULL DEFAULT 1 CHECK ≥ 1, `created_by` uuid NOT NULL, `created_at` timestamptz NOT NULL,
    `updated_by` uuid NOT NULL, `updated_at` timestamptz NOT NULL, `archived_at` timestamptz NULL; index `board_topic` (`topic_id`, `position`, `id`), index `board_org` (`org_id`, `id`)
  - Notes: a stored board of a topic; `topic_id` never changes; at most 10 live and 50 stored per topic; a topic without a live board has the computed default board, which needs no row
- Table: `board_column`
  - Columns: `id` uuid PK (UUIDv7 chosen by the client), `board_id` uuid NOT NULL FK `board`, `org_id` uuid NOT NULL, `position` integer NOT NULL CHECK ≥ 0, `wip_max` integer NULL CHECK 1 to 9999, `archived_at` timestamptz NULL; index `board_column_board` (`board_id`, `position`, `id`)
  - Notes: a column of a board in its order with its WIP limit (NULL: none); archiving is final; at most 10 live and 50 stored per board
- Table: `board_column_status`
  - Columns: `id` uuid PK (the hub's), `board_id` uuid NOT NULL FK `board`, `column_id` uuid NOT NULL FK `board_column`, `org_id` uuid NOT NULL, `status_id` uuid NULL FK `workflow_status`, `category` text NULL CHECK in (`todo`,`inProgress`,`completed`), `added_at` timestamptz NOT NULL, `ended_at` timestamptz NULL; CHECK `board_column_status_key` (exactly one of `status_id` and `category`);
    unique index `board_column_status_one` (`board_id`, COALESCE(`status_id`::text, `category`)) WHERE `ended_at` IS NULL; index `board_column_status_column` (`column_id`, `id`) WHERE `ended_at` IS NULL; index `board_column_status_status` (`status_id`) WHERE `ended_at` IS NULL
  - Notes: one status a column shows: a default status by its category, any other by its ID; a status stands in at most one live column of a board; a changed map ends the row and adds one

`task` gains `rank` text COLLATE "C" NOT NULL, CHECK `task_rank_form` (`^[0-9a-z]{0,39}[1-9a-z]$`: at most 40 base-36
digits, never ending in `0`), the deferrable unique constraint `task_rank_unique` (`org_id`, `rank`) DEFERRABLE
INITIALLY IMMEDIATE (checked at the end of every statement; a transaction that changes ranks in more than one statement
defers it to its commit), and the indexes `task_topic_rank` (`topic_id`, `rank`) WHERE `topic_id` IS NOT NULL and
`task_wg_rank` (`wg_id`, `rank`).
`task_counter` gains `rank_last` bigint NULL, the last head of the organization's tasks, and `rank_offset` bigint NOT
NULL DEFAULT 0, how far its heads run ahead of the clock, with CHECK `task_counter_rank_offset` (`rank_offset` from 0
below 36^10, the number of heads, so the trigger's sum of the clock and the offset never passes bigint, whoever writes
the row): together the one source of the rank of its new tasks (exported and restored with the organization).
A head is ten base-36 digits and `i` (`hub.rank_head(n)`); its value is a moment in microseconds since 1970.
The migration gives every existing task of an organization, by `created_at`, then `id`, the head of its `created_at`,
raised to one above the previous task's head where that is not later; the column is added NULL, filled, then set NOT
NULL, and each organization's `rank_last` is set to its highest head.
The functions `hub.rank_head(bigint)` (from 36^10 on it refuses with the constraint name `task_rank_exhausted`),
`hub.rank_value(text)` (the value of a head, NULL for any other rank, the twin of `agent_hub.boards.rank.number`) and
`hub.board_status_key(topic, status, category)` (the status a task stands in by the stored configuration, the twin of
`agent_hub.workflows.store.final_status`, written as a board's map writes it) are EXECUTE for the writer.

The trigger `task_rank_assign` (BEFORE INSERT OR UPDATE OF `rank`) gives every task inserted without a rank the head of
the database's clock at its insert plus `rank_offset`; where that does not pass `rank_last`, one above it, raising
`rank_offset` by the difference; it stores both - on the counter row `task_number` (which fires first) locks for every
insert already, so it takes no other lock and reads no other task, whoever inserts and whatever the feature switch says;
from the last head on, and for a `rank_last` at the type's maximum, it refuses with `task_rank_exhausted`.
A head written explicitly - on insert (a restore) or on update - raises `rank_last` to it, so the next new task stands
after it.
No rank depends on another organization; after a jump of the source ahead of the clock, which only an outside writer
or a clock behind brings about, the heads follow the clock plus the raised offset from the next create on.
The rank is hub-internal: no answer, audit detail, frame or cursor names one (ADR-906 §3 and §12 invariant 2), so
whatever two heads differ by - the time between their inserts, or one per create where creates follow each other
within one microsecond or the clock stands still - reaches no client.
A rank of another form written by a statement above every head stays above every later create; no route writes one.
A move never takes a rank at or above the next head above its gap, and a spread never shifts a task across one
(`agent_hub.boards.rank.limit`, `floor`, `ceiling`); a spread shifts every rank of its run by the one distance
`agent_hub.boards.rank.SHIFT`.
The migration's cost: the ADD COLUMN holds the ACCESS EXCLUSIVE lock of `task` for the rest of its transaction (no
read or write of a task until its commit), the one UPDATE writes a new version of every task row, one statement writes
each organization's counter row, then SET NOT NULL scans the table and the unique constraint and the two indexes are
built - measured 30.2 s for 200 000 tasks of 40 organizations on 4 CPUs, linear in the number of tasks.
The history triggers `board_history`, `board_column_history`,
`board_column_status_history` and `task_history_rank` (watching `rank` of `task`, created after the migration filled
the column, so the migration writes no history row) keep every overwritten value (§2.10); no route answers a row of
`row_history`, so the kept ranks stay the hub's as well.

#### 2.4.10 Start and due dates and the due days (WM-09, ADR-906 §5 and §9)

Migration `20261216091853_work_dates` (`-- requires: 20261214072516_work_logs`).
Days, IDs and a time only.
An organization, workgroup or task ID of the new table has no foreign key (as in §2.4.6).
Nothing is deleted: the writer role has `SELECT` and `INSERT` on `task_due_day`, and every overwritten date of a task
is kept (§2.10).

- Table: `task_due_day`
  - Columns: `task_id` uuid NOT NULL, `day` date NOT NULL, `org_id` uuid NOT NULL, `wg_id` uuid NOT NULL, `at` timestamptz NOT NULL; PRIMARY KEY (`task_id`, `day`); index `task_due_day_order` (`at`, `task_id`)
  - Notes: one row per task and UTC day on which the due-day job `dates.due` found the task's due day reached (`agent_hub.dates.due`, ADR-906 §12 invariant 15: the hub's day without a reader is the UTC day).
    It is the record of "once" - the job inserts with ON CONFLICT DO NOTHING and notifies only for the rows it inserted - and the event the trigger "a due day reached" of a rule (ADR-906 §8, WM-14) reads in the order of `task_due_day_order`.
    Append-only by grant.

The sub-tasks that follow a task to another topic after the request (inventory V39; ADR-906 §2; migration
`20261222125420_task_follow`) are recorded in `task_follow`, one row per parent.
IDs, codes, a number and times only; nothing is deleted: the writer role has `SELECT`, `INSERT` and `UPDATE`, and every
overwritten value is kept by `task_follow_history` (§2.10).

- Table: `task_follow`
  - Columns: `task_id` uuid PRIMARY KEY REFERENCES `task`, `org_id` uuid NOT NULL, `wg_id` uuid NOT NULL, `topic_id` uuid NULL, `requested_by` uuid NOT NULL, `requested_at` timestamptz NOT NULL, `state` text NOT NULL CHECK IN (`running`, `done`, `failed`), `attempts` integer NOT NULL DEFAULT 0 CHECK 0 to 5
  - Columns (continued): `next_at` timestamptz NOT NULL, `finished_at` timestamptz NULL, `reason` text NULL CHECK IN (`keys_exhausted`, `attempts_exhausted`), `frames` boolean NOT NULL DEFAULT false
  - Constraints: CHECK `task_follow_end` (`finished_at` set exactly when not `running`), CHECK `task_follow_reason` (`reason` set exactly when `failed`); index `task_follow_due` (`next_at`, `task_id`) WHERE `state` = 'running'
  - Notes: written by the fields route in the transaction of the move (a new `running` follow in place of the parent's earlier one) and by the job `workitems.follow` (`agent_hub.workitems.follow`): a failed step raises `attempts` (the failed steps in a row) and `next_at`, a step that moves sub-tasks sets `attempts` back to 0, the end sets `done` or `failed` with `finished_at`.
    `topic_id` is the topic the parent was moved to, `requested_by` the person who moved it, the actor of the sub-tasks' audit rows.
    `frames`: the parent moved under another epic, so the sub-tasks' frames are owed; the job sends them once nothing is left to move.
    `generation` bigint NOT NULL DEFAULT 1 CHECK at least 1: 1 for the parent's first follow, one more with each new follow; the job ends a follow or counts its failure only while the row still has the generation it read, so a new move of the parent never inherits the end or the failures of the follow it replaced.
  - Changed by WM-14 (migration `20261222223457_task_follow_requester`): `requested_by` is NULL when the hub moved the parent; `requested_kind` text NOT NULL DEFAULT 'user' CHECK IN (`user`, `hub`), `rule_id` uuid NULL and `run_id` uuid NULL are added.
    CHECK `task_follow_requester`: `requested_by` set exactly when the kind is `user`; CHECK `task_follow_rule`: `rule_id` and `run_id` both set or both null, set only for the kind `hub`.
    An automation rule's action that moves a parent records the hub as the requester with the rule and the run (ADR-906 section 8: a rule is no person); the job writes the sub-tasks' rows under that requester, the hub's with `rule_id` and `run_id` in their detail as the engine's own rows.
    The trigger `task_follow_requester_kind` (BEFORE INSERT OR UPDATE) makes a row that names a person a person's (`user`, no rule, no run), so the previous hub code, which knows none of the new columns, can insert a follow and overwrite a rule's follow during a rollout (ADR-906 section 12, invariant 6).

The move of a topic's tasks after a change of its workflow or an archive of a status (inventory V-PR2190-b; ADR-906 §1;
migration `20261223205700_topic_move`) is recorded in `topic_move`, one row per topic.
IDs, codes, numbers and times only; nothing is deleted: the writer role has `SELECT`, `INSERT` and `UPDATE`, and every
overwritten value is kept by `topic_move_history` (§2.10).

- Table: `topic_move`
  - Columns: `topic_id` uuid NOT NULL, `org_id` uuid NOT NULL, PRIMARY KEY (`org_id`, `topic_id`), FOREIGN KEY (`org_id`, `topic_id`) REFERENCES `topic_workflow` (`org_id`, `topic_id`), that table's primary key (a topic ref is unique only within its organization, migration `20261223193552_topic_per_org`),
    `statuses` uuid[] NOT NULL DEFAULT '{}' CHECK at most 20,000, `requested_by` uuid NOT NULL, `requested_at` timestamptz NOT NULL, `state` text NOT NULL CHECK IN (`running`, `done`, `failed`)
  - Columns (continued): `attempts` integer NOT NULL DEFAULT 0 CHECK 0 to 5, `next_at` timestamptz NOT NULL, `finished_at` timestamptz NULL, `reason` text NULL CHECK IN (`attempts_exhausted`), `moved` bigint NOT NULL DEFAULT 0, `generation` bigint NOT NULL DEFAULT 1 CHECK at least 1
  - Columns (continued): `cursor_status` uuid NULL and `cursor` uuid NULL, both set or both null (CHECK `topic_move_cursor`): the status the job works on and the highest task ID it moved of it, where its next step and the count of the read start
  - Columns (continued): `skipped` uuid[] NOT NULL DEFAULT '{}' CHECK at most 100: the tasks of `cursor_status` below the cursor a step passed over because another transaction held their rows (`SKIP LOCKED`), taken by their keys later and counted by the read and the probes; empty without a cursor (CHECK `topic_move_skipped`)
  - Columns (continued): `swept` uuid NULL: the cursor before the job's last step, set only with a cursor (CHECK `topic_move_swept`); the read ahead of the next step reads the index entries of the tasks between the two, so the index marks them dead
  - Columns (continued): `noted_at` timestamptz NOT NULL DEFAULT `now()`: the start of the transaction that last added statuses to the move (a change, an archive, the reconciliation, a retry), by the database's clock; the move is reconciled once a round of the reconciliation that began later went over every topic (`topic_move_scan.settled_at`, the read's `reconciled`)
  - Constraints: CHECK `topic_move_end` (`finished_at` set exactly when not `running`), CHECK `topic_move_reason` (`reason` set exactly when `failed`), CHECK `topic_move_done` (a `done` move holds no status); index `topic_move_due` (`next_at`, `topic_id`) WHERE `state` = 'running'
  - Notes: written by `PUT /v1/orgs/{org}/topics/{topic}/workflow` and `PUT /v1/orgs/{org}/workflows/{workflow}` in the transaction of the change (the statuses whose tasks of the topic are to move, added to a running or failed move, under the next `generation`).
    Written by the job `workflows.moves` (`agent_hub.workflows.moves`): a step moves tasks and raises `moved`, a status without a task leaves `statuses`, an empty list ends the move `done`, a failed step raises `attempts` and `next_at`, the fifth in a row ends it `failed`.
    Written by the retry `POST …/workflow/move/retry`.
    The migration records a running move for every topic whose tasks hold a status that is no live status of the topic's workflow.
    The job's round over every topic records the move of every such status no running or failed move names (`moves.reconcile`; a change of the previous hub code during a rolling deploy, ADR-906 section 12, invariant 6).

- Table: `topic_move_scan`
  - Columns: `id` smallint PRIMARY KEY CHECK `id` = 1, `org_id` uuid NULL, `topic_id` uuid NULL, both set or both null (CHECK `topic_move_scan_place`), `at` timestamptz NOT NULL, `round_at` timestamptz NULL, `settled_at` timestamptz NULL, `failures` smallint NOT NULL DEFAULT 0, `passed_over` boolean NOT NULL DEFAULT false
  - Notes: the place of the round of the job `workflows.moves` over every topic (`moves.reconcile`): the topic it looked at last (none: the next pass starts at the first topic) and the time of that pass, the start of the round it is in (`round_at`) and of the last round that went over every topic (`settled_at`),
    by the database's clock and no later than the oldest open transaction of the hub at the round's start; a move whose `noted_at` is earlier than `settled_at` is reconciled; `failures` counts the passes in a row that failed at the topic after the place, and after three (`moves.FAILURES_MAX`) the next pass passes over that topic, logs its IDs and goes on,
    marking the round (`passed_over`), which then does not settle; written by the job alone (class `cursor`, migration `20261223205700_topic_move`), not exported, so a restored hub starts the round again.

`workflow_status` gains `archive_noted_at` timestamptz NULL (migration `20261223205700_topic_move`): the start of the
transaction that archived the status when that writer recorded no move (the previous hub code), null otherwise; written
only by the trigger `workflow_status_archive_noted` whenever `archived_at` changes (not during a restore).
A take-back
of such an archive waits until a round of the reconciliation that began later went over every topic.

`task` gains the index `task_topic_status` (`org_id`, `topic_id`, `status_id`, `id`) WHERE `status_id` IS NOT NULL,
built concurrently (migration `20261223205701_task_topic_status`): the next tasks of a step of the move and the probe
whether a topic's tasks hold a status, each by organization and topic (a topic ref is unique only within its
organization).

`task` gains two columns: `start_date` date NULL CHECK `task_start_date` and `due_date` date NULL CHECK
`task_due_date`, each a day from 1900-01-01 to 2999-12-31 (`agent_hub.tasks.days.DAY_MIN` and `DAY_MAX`, the one bound
of the fields route, the contract `work_day`, the query language and the agent tool; a test compares them), and
CHECK `task_dates_order` (`start_date` ≤ `due_date` where both are set).
NULL is no date, which every existing task takes without a rewrite of its row.
Indexes: `task_due` (`wg_id`, `due_date`) WHERE `due_date` IS NOT NULL and `task_start` (`wg_id`, `start_date`) WHERE
`start_date` IS NOT NULL serve a query over a date within the workgroup of the task list; `task_due_open` (`due_date`,
`id`) WHERE `due_date` IS NOT NULL AND `status` <> 'completed' serves the scan of the due-day job; `task_topic_epic`
(`topic_id`, `rank`) WHERE `issue_type` IN ('epic', 'custom') serves the timeline, which reads a topic's epics by rank.
The history trigger `task_history_dates` (watching `start_date`, `due_date`) keeps every overwritten date (§2.10), a
cleared one included.
The previous hub code names neither column nor the table (ADR-906 §12 invariant 6).

#### 2.4.11 Sprints and story points (WM-07, ADR-906 §4)

Migration `20261216091619_sprints` (`-- requires: 20261214072649_boards`, `20261214072516_work_logs`).
IDs, codes, numbers, UTC days and times only; the name and the goal of a sprint are the sealed event `sprint.profile`
of the organization.
An organization or user ID has no foreign key (as in §2.4.6).
Nothing is deleted: the writer role has `SELECT`, `INSERT`, `UPDATE` on `sprint`, and every overwritten value is kept
(§2.10).

- Table: `sprint`
  - Columns: `id` uuid PK (UUIDv7 chosen by the client), `org_id` uuid NOT NULL, `board_id` uuid NOT NULL FK `board`, `number` integer NOT NULL CHECK `sprint_number_range` 1 to 2000, `state` text NOT NULL DEFAULT `planned` CHECK `sprint_state_code` in (`planned`,`active`,`closed`), `start_date` date NULL, `end_date` date NULL,
    `started_at` timestamptz NULL, `started_by` uuid NULL, `completed_at` timestamptz NULL, `completed_by` uuid NULL, `created_by` uuid NOT NULL, `created_at` timestamptz NOT NULL, `archived_at` timestamptz NULL, `archived_by` uuid NULL;
    CHECK `sprint_days` (both days or neither, the end not before the start, at most 366 days, the years 1900 to 2999), CHECK `sprint_state_times` (the start and the completion are set exactly in the states that have them, an active or closed sprint has its days), CHECK `sprint_archived` (only a planned sprint is archived, `archived_at` and `archived_by` together);
    unique index `sprint_number` (`board_id`, `number`), unique index `sprint_active` (`board_id`) WHERE `state` = `active`
  - Notes: a sprint of a stored board of mode `scrum`; `board_id` and `number` never change; at most 20 planned and active (not archived) and 2000 sprints in all per board; a closed sprint stays for the reports

`task` gains `sprint_id` uuid NULL FK `sprint` (the sprint the task is in, NULL: the backlog) and `points` integer
NULL with CHECK `task_points` 0 to 999 (the story points), and the indexes `task_sprint` (`sprint_id`, `rank`) WHERE
`sprint_id` IS NOT NULL - the tasks of a sprint by rank and the capacity's count -, `task_backlog` (`topic_id`,
`rank`) WHERE `sprint_id` IS NULL AND `status` <> `completed` - the backlog proper of a topic by rank - and `task_todo`
(`topic_id`, `rank`) WHERE `status` = `todo` - the backlog of a board of another mode by rank, which then passes no
completed task of the topic; the three indexes are built concurrently after the migrations' transaction, by migration
`20261216170512_sprint_task_indexes` (`-- transaction: none`), so they block no write of a task.
The two columns take the ACCESS EXCLUSIVE lock of `task` until the migrations' transaction commits: the CHECK reads
every row once (24.6 to 31.5 ms at 200,000 tasks), the foreign key checks nothing on a column of NULLs.
`board` gains `estimate_unit` text NOT NULL DEFAULT `tasks` with CHECK `board_estimate_unit` in (`points`, `time`,
`tasks`), the unit every figure of the board, its backlog and its sprints counts in.
All three are added without a rewrite of the rows: NULL or a constant default.

The trigger `task_tree_sprint` (BEFORE UPDATE OF `sprint_id`, `parent_id`, `issue_type`, `type_id`, `topic_id`; ENABLE
ALWAYS; after `task_tree` by the order of the names) keeps a task's sprint valid for every writer and whatever the
feature switch says: an epic is in no sprint; a sub-task is in the sprint its parent is in while that is planned or
active and not archived, else in none, except that a completed sub-task keeps the closed sprint it stands in and a
reopened one leaves it for the backlog; a task
whose topic is not the topic of its sprint's board leaves the sprint; and no task enters a closed or archived sprint
(check violation `task_sprint_closed`, answered `409 conflict` `state`).
The trigger `task_reopen_sprint` (AFTER UPDATE, WHEN the row's status leaves `completed` and it has a sprint; ENABLE
ALWAYS) takes a task out of a closed sprint once it is reopened, for every writer, so a closed sprint holds only
completed tasks: it sets the sprint to NULL, for a sub-task too (`task_tree_sprint` keeps it NULL), so a reopen, which
takes no lock of the sprints, fills no sprint.
It runs after the row is written because the triggers `task_status` and `task_workflow_status` decide the
category whatever the write names.
The capacity of a sprint (50 tasks) is the routes' check under the organization's lock of its sprints, not the
trigger's, so a write of the previous hub code is never refused (ADR-906 §12 invariant 6).
The history triggers `sprint_history` and `task_history_sprint` (watching `sprint_id` and `points` of `task`) keep every
overwritten value (§2.10).
The backup exports `board`, its columns and `sprint` before `task` (a task's sprint refers to a sprint, a sprint to its
board).

#### 2.4.12 Automation rules, their runs and offers (WM-14, ADR-906 §8)

Migration `20261219174512_automation_rules` (`-- requires: 20261216091853_work_dates`, `20261216091619_sprints`).
IDs, codes, numbers and times only; the name and the description of a rule are the sealed event `rule.profile` of the
organization.
An organization, workgroup, task or user ID has no foreign key (as in §2.4.6): a foreign key to `task` would take the
task's row `FOR KEY SHARE` before the job's own lock of it.
Nothing is deleted: the writer role has `SELECT`, `INSERT`, `UPDATE` on `automation_rule` and `automation_offer`
and `automation_cursor`, `SELECT`, `INSERT` on `automation_run`; the history triggers
`automation_rule_history` and `automation_offer_history` keep every overwritten row (§2.10).

- Table: `automation_rule`
  - Columns: `id` uuid PK (UUIDv7 chosen by the client), `org_id` uuid NOT NULL, `topic_id` uuid NULL (NULL: the whole organization), `trigger` text NOT NULL CHECK `automation_rule_trigger` (the seven triggers), `trigger_field` text NULL CHECK `automation_rule_trigger_field`, `condition` jsonb NOT NULL CHECK an object, `actions` jsonb NOT NULL CHECK an array of 1 to 10,
    `state` text NOT NULL CHECK `automation_rule_state` in (`enabled`,`disabled`,`archived`), `version` integer NOT NULL CHECK 1 to 1000000, `saved_by` uuid NOT NULL, `saved_at` timestamptz NOT NULL, `created_by` uuid NOT NULL, `created_at` timestamptz NOT NULL, `archived_by` uuid NULL, `archived_at` timestamptz NULL, `since_seq` bigint NOT NULL CHECK >= 0;
    CHECK `automation_rule_field` (a field exactly for `field_changed`), CHECK `automation_rule_archived` (the archive mark exactly in the state `archived`); index `automation_rule_org` (`org_id`, `id` DESC), index `automation_rule_live` (`org_id`, `trigger`, `id`) WHERE `state` = `enabled`
  - Notes: at most 200 rules not archived and 2000 in all per organization; `saved_by` is the person whose rights the rule acts with; `since_seq` the audit row of its last save, after which alone it runs
- Table: `automation_run`
  - Columns: `id` uuid PK (UUIDv7 of the hub), `rule_id` uuid NOT NULL, `rule_version` integer NOT NULL, `org_id`, `wg_id`, `task_id` uuid NOT NULL, `trigger` text NOT NULL, `seq` bigint NOT NULL (the audit row of the event), `event_key` text NOT NULL CHECK `automation_run_event_key`, `chain_id` uuid NOT NULL, `depth` smallint NOT NULL CHECK 0 to 100,
    `outcome` text NOT NULL CHECK `automation_run_outcome` (the nine outcomes), `acted_as` uuid NOT NULL (the saver at the run), `at` timestamptz NOT NULL;
    unique index `automation_run_once` (`rule_id`, `task_id`, `event_key`), indexes `automation_run_task` (`task_id`, `id` DESC), `automation_run_rule` (`rule_id`, `wg_id`, `id` DESC), `automation_run_recent` (`rule_id`, `wg_id`, `at`) of the runs that set out to act, `automation_run_chain` (`chain_id`, `rule_id`, `task_id`)
  - Notes: append-only; the unique index is the record of "once" of a run
- Table: `automation_offer`
  - Columns: `id` uuid PK, `rule_id`, `run_id`, `org_id`, `wg_id`, `task_id` uuid NOT NULL, `offered_to` uuid NULL, `created_at` timestamptz NOT NULL, `state` text NOT NULL CHECK `automation_offer_state` in (`open`,`taken`,`dismissed`,`lapsed`), `answered_by` uuid NULL, `answered_at` timestamptz NULL;
    CHECK `automation_offer_answer` (`answered_at` exactly when not open, `answered_by` exactly when taken or dismissed); index `automation_offer_task` (`task_id`, `id` DESC), unique index `automation_offer_open` (`task_id`) WHERE `state` = `open`
  - Notes: at most one open offer per task; an open offer whose person may no longer write the task lapses when a rule makes the next offer on it
- Table: `automation_cursor`
  - Columns: `id` smallint PK CHECK 1, `seq` bigint NOT NULL CHECK >= 0, `at` timestamptz NOT NULL, `paused` boolean NOT NULL DEFAULT FALSE (the feature was off at the last pass), `held_seq` bigint NULL, `held_tries` smallint NOT NULL DEFAULT 0 CHECK 0 to 100 (the passes a transient error ended at the event `held_seq`)
  - Notes: one row, the place of the job `automation.rules` in the audit chain; the migration starts it at the newest audit row (one probe of the primary key of `audit`)

The migration creates four tables - three empty, the cursor with its one row - and reads no existing row beyond the newest
audit row.

#### 2.4.13 The projections of the reports (WM-12, ADR-906 §7)

Migration `20261219174310_reports` (`-- requires: 20261216091619_sprints`).
IDs, codes, numbers and times only, no foreign key: every row is derived from `audit` by the job `reports.project`
(`agent_hub.reports.projection`), their only writer; `agent-hub reports-reset`, one run at a time, puts the cursor
back to the first row and sets the marker `reset_at` in one short durable transaction, deletes the derived rows in
steps of at most 5,000 rows, each a transaction of its own, and clears the marker in a last durable transaction; while
the marker is set the job does not step, whatever the tables hold, and logs each pass that a reset has begun and not
ended (a reset stopped before its end is ended by the next run of the command), then it computes the rows anew from
`audit` in its steps.
`agent-hub rebuild-projections` neither locks nor digests them (`agent_hub.backup.rebuild.NOT_PROJECTED`): computing
them in its transaction, which locks every table it rebuilds, took 145 s per 2,000,000 audit rows.
Class `projection` of §2.10 (`report_cursor`: `cursor`); the writer role has `SELECT`, `INSERT`, `UPDATE`, `DELETE`
(`report_cursor`: no `DELETE`).
Unlike the projections of point 3 of section 2, these are not written in the transaction of their source row: the
audit row is appended last, under the global audit lock that every audited write waits for, and a projection written
there would hold every writer of the hub; the job reads the chain by its key after the commits instead (its reasons:
the docstring of `agent_hub.reports.projection`).
The nil UUID as `wg_id` of `report_topic` and `report_sprint_series` is the sum over every workgroup of the scope.

- Table: `report_cursor`
  - Columns: `id` smallint PK CHECK 1, `seq` bigint NOT NULL CHECK >= 0 (the last audit row the job read), `stepped_at` timestamptz NOT NULL, `reached_at` timestamptz NULL (the last time the job stood at the head of the chain; null after a reset until it stands there again, and the answers' `projected_at`, the time of the last step `stepped_at`, is null while it is), `reset_at` timestamptz NULL
  - Notes: `reset_at` is the time a run of `agent-hub reports-reset` began, while it has not ended; the job does not step while it is set
- Table: `report_task`
  - Columns: `task_id` uuid PK, `wg_id` uuid NOT NULL, `topic_id` uuid NULL, `category` text NULL CHECK in (`todo`,`inProgress`,`completed`), `status_id` uuid NULL, `sprint_id` uuid NULL, `points` integer NULL, `estimate_seconds` bigint NULL, `remaining_seconds` bigint NULL, `seq` bigint NOT NULL CHECK >= 1; index `report_task_sprint` (`sprint_id`) WHERE `sprint_id` IS NOT NULL
  - Notes: what the audit said last of a task, the state its next row changes; no report reads it
- Table: `report_topic`
  - Columns: `topic_id` uuid, `wg_id` uuid, `bucket` timestamptz (the start of a quarter hour, UTC), `created` bigint NOT NULL, `resolved` bigint NOT NULL, `flow` jsonb NOT NULL CHECK an object; PK (`topic_id`, `wg_id`, `bucket`)
  - Notes: the state at the end of the quarter hour: the tasks that entered the topic and those that reached `completed` in it, counted since the first row, and its tasks per status (`<category>` or `<category>/<status_id>`)
- Table: `report_sprint_series`
  - Columns: `sprint_id` uuid, `wg_id` uuid, `bucket` timestamptz, `tasks`, `points`, `seconds`, `done_tasks`, `done_points`, `done_seconds`, `logged_seconds` bigint NOT NULL; PK (`sprint_id`, `wg_id`, `bucket`)
  - Notes: the sprint's tasks and done tasks in the three units of a board at the end of the quarter hour, and the seconds logged on its tasks
- Table: `report_sprint`
  - Columns: `sprint_id` uuid, `wg_id` uuid, `committed_tasks`, `committed_points`, `committed_seconds` bigint NOT NULL, `completed_tasks`, `completed_points`, `completed_seconds` bigint NULL; PK (`sprint_id`, `wg_id`)
  - Notes: what the sprint held at its start and its done tasks at its completion
- Table: `report_scope_wg`
  - Columns: `scope_id` uuid, `wg_id` uuid; PK (`scope_id`, `wg_id`)
  - Notes: the workgroups that have rows of a topic or a sprint
- Table: `report_worklog`
  - Columns: `worklog_id` uuid PK, `sprint_id` uuid NOT NULL, `wg_id` uuid NOT NULL
  - Notes: per work log booked on a sprint, that sprint and the task's workgroup: a later void or edit of the log takes its seconds back from there; no report reads it

The migration creates empty tables and touches no existing table or row; the job fills them from the audit rows that
exist, in steps of at most 500 applied rows, each a short transaction of its own that takes no lock a request takes.
The backup exports none of them: a restored hub projects its audit again.

### 2.5 Operations

- Table: `operation`
  - Columns: `id` PK, `org_id`, `wg_id`, `task_id`, `session_id`, `device_id`, `actor_id` (task owner), `github_identity` NULL, `triggered_by` NULL (KOR-47), `type`, `state` CHECK in (`received`,`rejected`,`accepted`,`duplicate`,`denied`,`executing`,`succeeded`,`failed`,`expired`), `error_code` NULL, `retryable` bool, `dedupe_epoch` NULL, `dedupe_tag` NULL, `duplicate_of` NULL, `attempt` int,
    `params_event_id` NULL, `result_event_id` NULL, `created_at` (session request time), `decided_at`, `started_at`, `finished_at`, `executor_id` NULL (hub migration `20261210111730_central_executor`; partial indexes `operation_executor_open` (`executor_id`,`decided_at`) WHERE open and `operation_routed` (`device_id`,`decided_at`) WHERE `executor_id` IS NOT NULL;
    for the field `routed` of the desired state `operation_routed_open` (`device_id`,`decided_at`,`id`) WHERE routed and open and `operation_routed_finished` (`device_id`,`finished_at`) WHERE routed, built concurrently, hub migration `20261216141431_operation_routed_window_indexes`)
    The partial index `operation_verdict` (`session_id`,`decided_at`,`id`, only `review.verdict`; hub migration `20261230142718_operation_verdict`, #4537) finds the verdict that gave a review record.
    The partial index `operation_placed_unanswered` (`session_id`,`created_at`,`finished_at`, only a `workvm.request` or `test.run` that failed `workvm_unavailable`; hub migration `20270101001218_placed_unanswered_requests`, built concurrently, #4913) finds the failed start around the start of a placed VM (`agent_hub.scheduler.health.PLACED_SQL`).
    The indexes `operation_wg_type` (`wg_id`,`type`,`state`,`created_at` DESC,`id` DESC) and `operation_wg_state` (`wg_id`,`state`,`created_at` DESC,`id` DESC), built concurrently (hub migration `20261226160743_operation_filter_indexes`, V54), list a workgroup's operations of a type or state.
    for the search of the job `operations.expire` the partial index `operation_unstarted` (`created_at`,`id`) WHERE `state` IN (`received`,`accepted`), built concurrently, hub migration `20261224193351_operation_unstarted_index`;
    for its search of lost operations (ADR-4685) the partial index `operation_executing` (`started_at`,`id`) WHERE `state` = `executing`, built concurrently, hub migration `20261231071100_step_wake_indexes`;
    `boot_key` bytea(32) NULL and `boot_sig` bytea(64) NULL, both or neither (check `operation_handover_boot`, hub migration `20261216063512_operation_handover`);
    `mirror_target` bytea(32) NULL (check `operation_mirror_target`, hub migration `20261227150100_operation_mirror_target`);
    `test_vm` text NULL CHECK in (`waiting`,`running`) (check `operation_test_vm_check`, hub migration `20261231180000_operation_test_vm`)
  - Notes: `executor_id`: the central executor the hub routed an accepted credential operation to (ADR-538 step P1, 03-api.md §8.3); NULL: the session's device executes it.
    `boot_key`, `boot_sig`: the session's boot key and the device's signature over it that a registration names with its hand-over (ADR-538 §4b point 1, 03-api.md §8.3), set with the row and never changed; the hub only stores, compares and hands them on; NULL without a hand-over;
    `mirror_target`: the digest of what a reading GitHub operation reads, set with the row and never changed; the mirror answers the operation for that alone (ADR-2032 S9, #3069); NULL for every other operation and from a runner before `limits.api` 17;
    `test_vm`: whether the command of a `test.run` its runner carries out itself runs in its VM, as that runner says it (ADR-4759); NULL for every other operation and while the runner says nothing of it
- Table: `operation_transition` [AO]
  - Columns: (`operation_id`,`seq`) PK, `state`, `error_code`, `at`, `by_id`
- Table: `child_prompt` (migration `0104_child_prompts`)
  - Columns: `operation_id` uuid PK → `operation` on delete cascade, `session_id` → `session` on delete cascade (index with `routed_at`), `routed_at` timestamptz, `accepted_at` timestamptz NULL, `refusal` text NULL (an operation error code; never with `accepted_at`)
  - Notes: an instruction of a child that runs on another device than its parent (ADR-631 section 7, `agent_hub.operations.remote`): its `subagent.request` (written with the child) and every `subagent.instruct` / `subagent.stop` the parent's device routed (outbox item `child_prompt`);
    `accepted_at` when the child's device accepted it (a stop: when the hub stopped the child), `refusal` the code with which it refused it for good; the hub deletes no row (E-66): a row goes only with its operation or session (cascade);
    an instruction the child's device refused for good (step `refused`) stays stored with its code, and a refused `subagent.instruct` is listed in `remote_children[].refused` until the parent's device completed the operation
- Table: `child_jobs` (migration `0104_child_prompts`)
  - Columns: `id` uuid PK, `session_id` uuid → `session` on delete cascade (unique where `ended_at` IS NULL; index with `reported_at`), `reported_at` timestamptz (the first running report of the run, kept), `ended_at` timestamptz NULL
  - Notes: one run of jobs in the work VMs of a child on another device than its parent or of the sessions below it there, as its device reports it (`jobs` of its `session_transition`, ADR-631 section 5): opened by the first report that a job runs, ended (`ended_at`) by the report that none runs; the hub deletes no row (E-66): an ended run stays stored and a new running report opens a new row;
    a child that has not ended keeps its task on its device with an open run also while idle (`agent_hub.operations.remote.busy`)
- Table: `dedupe_slot`
  - Columns: (`wg_id`,`epoch`,`tag`) PK, `operation_id`, `expires_at`
  - Notes: slot taken on `accepted`, released on `failed`/`rejected`/`expired` of that operation
- Table: `review_claim` (migrations `20261214181503_review_claims` and `20261219191839_review_claim_model`, [ADR-1145](../adr/1145-one-review-comment-per-head.md))
  - Columns: `operation_id` uuid PK, `wg_id` uuid, `epoch` integer, `tag` text, `head` text (a commit ID of 40 or 64 hex characters), `run` text CHECK in (`first`,`second`), `defects` integer, `blocks_merge` boolean NULL (CHECK: null unless `run` is `second`),
    `model` text NULL (CHECK `review_claim_model`: null, or for `run` `second` 1 to 128 characters of `^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$`), `model_read` boolean not null default false (CHECK `review_claim_model_read`: `model` is null or `model_read` is true), `created_at` timestamptz, `released_at` timestamptz NULL
  - Notes: the review comment an operation the hub accepted is to post (`agent_hub.operations.reviews.claim`, check H3b of the registration); `epoch` and `tag` name the pull request as an opaque tag, as `dedupe_slot` and `milestone_pr` do (`crypto.pr_link_tag` of repository and number under the workgroup key of that epoch; the hub reads neither).
    The result of a review is its `defects` and, for Review 2, its `blocks_merge` (null when its block names none): a newer Review 2 with `blocks_merge` false clears an older blocking one of the same head, so it is no repetition.
    `model` is the model of a Review 2, the `model_number` every pass lane of its block names alike (null for Review 1 and when unknown); a Review 2 of another known model is no repetition, an unknown model on either side is one (fail closed).
    `model_read` is true when the registration named the key `model` (`limits.api` 7), so a null `model` means the lanes named none alike; it is false for every row from before the migration and for a registration without the key.
    The unique index `review_claim_live` (`wg_id`,`tag`,`head`,`run`,`defects`,`blocks_merge`,`model`) NULLS NOT DISTINCT WHERE `released_at` IS NULL holds at most one live row per result and model, so of two registrations close together the second is refused (`review_duplicate`).
    The hub claims under an advisory lock of pull request, head and kind, and also refuses a claim of the same result next to a live row of an unknown model, or of an unknown model next to a live row of any model.
    A live row with `model_read` false holds every model while its operation is not `succeeded` and always holds a review of an unknown model; it stops holding a Review 2 of a known model once its operation succeeded at least `reviews.SETTLED` (15 minutes) ago, and the posted reviews then decide.
    A row is released when its operation fails or expires (`released_at`, set once, `agent_hub.operations.reviews.release`) and never deleted (E-66).
- Table: `entry_repair` (migrations `20261225111114_entry_repair`, `20261226091200_entry_repair_asking_newest` and `20261226133500_entry_repair_asking_drop`, [ADR-2778](../adr/2778-a-session-assigns-who-repairs-an-ignored-entry.md))
  - Columns: (`repo_id` uuid FK `core_repo`,`list` text `test-results`/`response-times`,`entry` text 1-200) PK, `org_id` uuid, `task_id` uuid NULL, `number` integer NULL, `asking_task_id` uuid, `operation_id` uuid, `assigned_at` timestamptz
  - Notes: who repairs an ignored entry of a core repository's list, assigned by a session with `task.capture`, one target per entry for the whole organization: exactly one of `task_id` and `number` (a pull request of the same repository); the names are in the clear (04-crypto.md §7).
    Whether the target is open is read from `task.state` and `core_pull.state` and never kept here; the row passes to another target only once its own is closed or merged; `row_history` keeps the old row (E-66).
    `asking_task_id` is the task whose session assigned it (index `entry_repair_asking_newest` with `assigned_at`): a new assignment is refused while 50 of its newest 200 have an open target; `operation_id` is the operation, so its repetition answers the same.
- Table: `measuring_run` (migration `20261226105500_measuring_runs`, [ADR-2852](../adr/2852-the-hub-measures-develop-every-night.md))
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `head` (40 hex), `lists` text[] (since `20261226190000_measuring_placements`), `night` date NULL, `started_by` uuid NULL (never both; neither: see Renewal), `state` (`listing`, `measuring`, `entering`, `publishing`, `done`, `failed`, `stopped`), `reason` NULL, `stopped_by` NULL, `commit_sha` NULL, `number` NULL, `created_at`,
    `ended_at` NULL, `stands_since` NULL, `stands_at` NULL and `stands_why` NULL (the last three all or none, since `20261231083319_measuring_standstill`), `stands_failed` NULL and `stands_failed_at` NULL (both or none, since `20270101113000_measuring_standstill_repairs`)
  - Keys: UNIQUE (`repo_id`) WHERE `ended_at` IS NULL; UNIQUE (`repo_id`, `night`) WHERE `night` IS NOT NULL; index (`org_id`, `created_at` DESC, `id` DESC); index (`repo_id`, `number`) WHERE `number` IS NOT NULL (since `20261227030000_measuring_changes`)
    index (`org_id`, `repo_id`, `created_at`) WHERE `night` IS NULL AND `started_by` IS NULL (`measuring_run_renewal`, since `20261231184500_measuring_renewal`): the runs that renew rows before they are too old
  - Renewal: a run with neither `night` nor `started_by` is one the job `measuring.renew` started (`agent_hub.measuring.renewal`); the tries of a row are counted from these runs and kept nowhere else.
    One the night took over from is `failed` with the reason `night_began`, which the audit row `measuring_run.stop` of the hub also names, and counts as no try.
  - Notes: one measuring run of a core repository at one commit of develop, by the hub's clock or by hand (`agent_hub.measuring`); `commit_sha` is the commit the hub wrote for it and `number` the pull request it ended with, by which the hub knows that pull request (`agent_hub.prflow.measured`).
    The commit is kept as soon as it exists, so a run that is `publishing` or `failed` may have one without a `number`.
    `head` is the head of develop at the start as `core_branch.lists_sha` holds it, and `lists` the blob IDs of its two lists there: the VMs are planned from exactly these.
    `beside` uuid[] are the core repositories its VMs need next to the measured one, `beside_heads` text[] the head of develop of each at the start, as many (since `20261227073000_measuring_sources`).
    `follows_sha` NULL and `text_base` NULL (since `20261230155500_measuring_refresh`) belong to a commit the hub wrote anew for an open pull request: the head of the branch it follows, which is the hub's own as well, and the head of develop it was written on, only until the text of the pull request says what it holds.
    `text_sha` NULL and `open_text` NULL (both or none, since `20261230232000_measuring_pull_text`) are that text and the commit it belongs to: a pass that broke off is finished with them and without a read of GitHub ([E-93](../KONZEPT.md#e-93)).
    `text_again_at` NULL (since `20261231074000_measuring_text_again`) is set when GitHub took the text, also that of a new run: from then on the hub sends it once more, so that an older text that arrived late does not stay, and then empties all three.
    Beside a `text_base` it is a stale time an earlier version of the hub left, and counts for nothing.
    A text of another commit than `commit_sha` is never written: an earlier version of the hub wrote a newer commit and kept no text.
    `stands_since` is since when nothing moved a run under way, `stands_at` when the job `measuring.night` noticed, and `stands_why` the reason: `not_planned`, `not_published`, `no_task`, `no_device`, `no_order` (since `20270101113000_measuring_standstill_repairs`), `not_started`, `not_placed`, `vm_silent` or `unknown`.
    The hub empties them right after the event that moved the run again, and a run that ended keeps them.
    `stands_failed` is the kind of the error by which the hub cannot write these three, as a code without the text of the error, and `stands_failed_at` since when; the next write that works empties both, and a run that ended keeps them.
    Never deleted (E-66); every overwrite of the six tables is kept by `hub.keep_row()`, that of `measuring_source` without its links and that of `measuring_setting` without `given_up` and `given_up_at`.
- Table: `measuring_job` (same migration; `kind` since `20261226132000_measuring_job_kinds`, the placement since `20261226190000_measuring_placements`)
  - Columns: `id` PK, `org_id`, `run_id` → `measuring_run`, `kind` (`test`, `time`, `enter`), `state` (`waiting`, `placed`, `done`, `unfinished`), `attempts`, `losses` (0-2), `cores`, `seconds`, `device_id` NULL, `reason` NULL, `placed_at` NULL, `claim` uuid and `started_at` (both or none), `session_id` uuid NULL, `refused` uuid[], `refused_at` NULL, `waits_since`, `ended_at` NULL
  - Keys: index (`run_id`); index (`seconds` DESC, `id`) WHERE `state` = 'waiting'; index (`device_id`) WHERE `state` = 'placed'
    index (`org_id`, `started_at`) WHERE `started_at` IS NOT NULL (`measuring_job_begun`, since `20261230110000_measuring_capacity_bound`): whether a device started a VM of an organization lately
    index (`left_starts[1]`) WHERE `left_starts[1]` IS NOT NULL (`measuring_job_given_up`, since the same migration): the jobs with a VM the hub gave up lately
    index (`org_id`, `lost_started_at`) WHERE `lost_started_at` IS NOT NULL (`measuring_job_lost`, since `20261230130300_measuring_bounds_hold`): whether a VM of an organization that was lost later started lately
    index (`org_id`, `waits_since`) WHERE `lost_started_at` IS NOT NULL (`measuring_job_lost_at`) and index (`org_id`, `ended_at`) WHERE `started_at` IS NOT NULL AND `ended_at` IS NOT NULL (`measuring_job_vm_ended`), both since `20270101113000_measuring_standstill_repairs`: when a VM of an organization was last lost for its repetition, and when one last ended
  - Refusal: `refused_why` NULL (since the same migration) is the reason of the refusal at `refused_at`, a device's or the hub's own `no_order`; unlike `reason` it stays when the job is placed again.
  - Lost VM (since `20261230130300_measuring_bounds_hold`): `lost_started_at` NULL, when a device started the VM the platform lost first; the repetition empties `started_at`.
  - Given-up VMs (since `20261230110000_measuring_capacity_bound`): `left_devices` uuid[], `left_placements` integer[] and `left_starts` timestamptz[] (equally long, DEFAULT '{}') name the started VMs of the job the hub gave up, by a stop or because their device was offline, the newest first.
    Each counts within the bounds until its device's `ci.job` row says that it ended, at most 2 hours after its start (spec 16 §18.1b); a job loses at most two VMs, so it names no more.
  - Notes: one VM of a run; `attempts` numbers its placements and `losses` counts the VMs the platform lost: the first is repeated, after the second the job is `unfinished`.
    A device that refuses the VM before it exists costs no loss; `refused` keeps it out for a while.
    `claim` is the ID the device gave its start: another one is a runner that restarted, so its VM is lost.
    `session_id` is the session the newest placement was made for, whose workgroup the device serves and to which the VM is billed.
- Table: `measuring_source` (migration `20261227073000_measuring_sources`)
  - Columns: (`job_id` → `measuring_job`, `placement`) PK, `org_id`, `wanted`, `asked_at`, `links` jsonb NULL, `fetched_at` NULL
  - Keys: index (`asked_at`) WHERE `wanted`; index (`fetched_at`) WHERE `links` IS NOT NULL; index (`org_id`, `asked_at`) (`measuring_source_there`, since `20270101113000_measuring_standstill_repairs`): when a VM of an organization was last there
  - Notes: the source a VM of a run waits for: `wanted` until the job `measuring.source` has fetched GitHub's short-lived `links`, one per repository (`agent_hub.measuring.sources`).
    The job empties the links after two minutes; they are in no history row and not in the export.
- Table: `measuring_setting` (migration `20261226190000_measuring_placements`; the four bounds since `20261230110000_measuring_capacity_bound`)
  - Columns: `org_id` PK, `task_id` → `task`, `free_percent` (0-90), `set_by`, `set_at`
  - Bounds: `device_vms` DEFAULT 2 (1-4), `device_cores` DEFAULT 4 (1-6), `total_vms` DEFAULT 8 (1-32), `total_cores` DEFAULT 24 (16-64 since `20261230130300_measuring_bounds_hold`, 1-64 before): how many measuring VMs are placed at the same time and how many cores they have together, on one device and in all for the organization (spec 16 §18.1b).
  - Renewal (since `20261231184500_measuring_renewal`): `renew_hours` DEFAULT 24 (4-48), how many hours before a row of develop is too old the hub renews it.
    `given_up` jsonb NULL, no setting: the rows of develop that need a person, `{total, rows}` with every row, of which `GET /v1/orgs/{org}/measuring-runs` answers one page; null before they were stored first.
    It is written when it changed, in the transaction of the event that changes it, and by the job `measuring.renew` for what the passing of time changes (`agent_hub.measuring.renewal.keep`).
    About 0.2 KB per row (calculated), at most 5,000 rows per list of develop; `hub.row_history` leaves it out, because it follows from the lists, the runs and the pull requests, which keep their own history.
    `given_up_at` timestamptz NULL: when the hub last looked at these rows, at each change and with every pass of the job, also without a change.
  - Notes: the fixed task the VMs of the organization's runs belong to and are billed to, and the share of every device's VM memory they leave free; without a row no run starts.
- Table: `measuring_night` (migration `20261230102058_measuring_nights`; `left_at` since `20261230123852_measuring_night_left`)
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `night` date, `waits` NULL, `reason` NULL, `closed_at` NULL, `left_at` timestamptz NULL
  - Keys: UNIQUE (`repo_id`, `night`); index (`repo_id`) WHERE `closed_at` IS NULL; index (`org_id`, `night` DESC, `id` DESC) WHERE `reason` IS NOT NULL
  - Notes: one row per measured repository and night, kept by the job `measuring.night` in production alone (`agent_hub.measuring.nights`).
    The row of the coming night is open; it closes once its window has passed, with a `reason` only when the night had no run.
    `waits` is what the last pass within the window found: `no_task`, `run_under_way`, `not_read`, `lists_not_read`, `lists_moved` or `start_failed`; without any pass the reason is `no_pass`.
    After an outage of the hub every missed night gets its row, the oldest first, at most 30 per repository and call of `nights.keep`; until then the newest one added stays open beside the coming night, and the next call goes on after it with the nights that have no row.
    A pass calls it once; one that makes up for earlier ones calls it up to three times per kept night, of which it writes up to 31, so it adds at most 31 × 3 × 30 = 2,790 nights per repository.
    `left_at` is when a pass found the repository of the coming night not measured any more; a pass that finds it measured again before the window ended empties it.
    A night that closes with `left_at` has a reason only when a pass within the window had found one, and no night after it is added as missed.
    A closed row of a night that has passed never changes; a closed row whose window has not passed, as the hub before `left_at` left it, opens again without its `reason` and `left_at` once the repository is measured.
    Only what a pass saw before the window passed and could not record is still written afterwards, as of then (`agent_hub.measuring.observed`).
    What a pass does with every state of a row stands in [ADR-2852](../adr/2852-the-hub-measures-develop-every-night.md), "The rows of the nights".
- Table: `measuring_row` (migration `20261226105500_measuring_runs`; the last four columns since `20261227030000_measuring_changes`)
  - Columns: (`run_id` → `measuring_run`, `list` `test-results`/`response-times`, `entry`) PK, `org_id`, `job_id` → `measuring_job`, `report` NULL, `verdict` NULL (`pass`, `fail`), `at` NULL (all three or none), `enter_job_id` NULL → `measuring_job`, `was` NULL, `becomes` NULL (both or none), `milliseconds` NULL
  - Keys: index (`job_id`); index (`enter_job_id`) WHERE `enter_job_id` IS NOT NULL
  - Notes: one row of the two lists a run renews; `report` is the line the repository's own script printed, kept as soon as it is there; the names are in the clear as in `entry_repair` (04-crypto.md §7).
    `enter_job_id` is the VM that enters it; `was` and `becomes` are the line of the list at the commit and the one the script wrote for it, both empty where the script left it as it was.
    `milliseconds` is the duration of an endpoint as its VM read it.
- Table: `pull_note` (migration `20261226153000_pull_note`, [ADR-2925](../adr/2925-notes-about-a-pull-request-stay-on-the-platform.md))
  - Columns: `id` uuid PK (the operation's ID), `org_id` uuid, `wg_id` uuid, `repo_id` uuid NULL FK `core_repo`, `pull_id` uuid NULL FK `pull_record_pull`, `number` integer, `class` text `merge_blocker`/`task_todo`/`hint`/`measurement`, `head_sha` text, `session_id` uuid, `task_id` uuid, `at` timestamptz,
    `told_task_id` uuid NULL, `delivered_at` timestamptz NULL, `delivered_by` uuid NULL, `delivered_session` uuid NULL
  - Notes: a note of a task about a pull request, written with `pull.note`; exactly one of `repo_id` and `pull_id` names where the hub keeps the pull request; the text is the `operation.params` event of the operation (`ref` = `id`), sealed for the hub (04-crypto.md §7).
    `told_task_id` is the task responsible for the pull request when the note was written, null without one, for the author's own and for a closed one; the three columns of the delivery are set once, together, by the notice of the kind `note` (03-api.md §6.1).
    Indexes: `pull_note_by_pull` and `pull_note_outside_by_pull` (the notes of a pull request by ID), `pull_note_untold` (those a task was not told yet); no row is deleted, and `row_history` keeps the row before its delivery (E-66).

### 2.6 Whiteboards and notifications

- Table: `whiteboard_entry` [P]
  - Columns: `id` PK (= `ref`), `org_id`, `level` CHECK in (`org`,`workgroup`,`task`), `wg_id` NULL, `task_id` NULL, `author_id`, `created_event_id`, `latest_event_id`, `created_at`, `updated_at`, `deleted` bool, `notify` bool
  - Notes: projection of whiteboard events (history = the events).
    Indexes (`org_id`,`level`,`wg_id`,`task_id`,`created_at` DESC,`id` DESC), and for the entries of a workgroup's tasks newest first (ADR-1191, #2893, migration `20261226201845_whiteboard_entry_tasks`, built concurrently) (`wg_id`,`created_at` DESC,`id` DESC) WHERE `level` = `task`
- Table: `session_ping`
  - Columns: `id` PK, `session_id`, `kind` CHECK in (`whiteboard.entry`,`subagent.finished`,`operation.finished`), `level` NULL, `ref`, `created_at`, `delivered_at` NULL, `attempts` NULL (0 to 10), `next_at` NULL, `gave_up_at` NULL, `gave_up_reason` NULL CHECK in (`undelivered`,`device_offline`), `step_ended_at` NULL
  - Notes: durable content-free pings; undelivered rows are returned in `GET /v1/device/state`; set delivered by the outbox audit item `ping.delivered`; the hub writes `whiteboard.entry` rows and, for the end of a step a main session waits for, `operation.finished` and `subagent.finished` rows (ADR-4685, `agent_hub.notifications.steps`); a runner's own pings live in its `ping` table (KOR-07).
    The columns from `attempts` to `gave_up_reason` (hub migration `20261231071000_step_wake`) hold how far the delivery of a step's end is and stay NULL for a whiteboard entry.
    They are the attempts made (NULL while the session could not be asked yet, 0 for a ping the hub only keeps), when the job `notifications.wake_steps` looks again (`infinity`: the row waits for the task's next main session), and when and why the hub gave up.
    A row with 0 attempts is not listed in the device state.
    When the hub gives such a row up, its attempts become NULL, so it is listed from then on; the hub migration `20270101202500_step_wake_given_up_listed` did the same for the rows given up before.
    `delivered_at` is also set when the session's read of the step proves the wake without an acknowledgement, also after the hub gave it up, and when a second row asks once more for the same end (ADR-4685 section 4).
    A turn alone proves nothing: without a proof the second row is given up like any other.
    The hub migration `20270101164500_step_wake_asleep` makes the rows an earlier hub dropped or wrongly gave up due again.
    `step_ended_at` (hub migration `20270101012500_step_wake_ends`) is when the step ended, from which the task shows its wait for the wake, also when the row was written later; NULL for a whiteboard entry and for a row of before, whose `created_at` counts.
    The ping that an open step of the session was closed (kind `whiteboard.entry`, `ref` = the step's task) has it too, equal to `created_at`; by it the page of a device counts that ping as a wake (hub migration `20270101180000_device_ping_turn` filled it in the undelivered ones).
    Partial index `session_ping_due` (`next_at`, `id`) WHERE `next_at` IS NOT NULL, built concurrently, hub migration `20261231071100_step_wake_indexes`.
    Partial index `session_ping_subagent` (`ref`, `created_at`) WHERE `kind` = `subagent.finished`, built concurrently, hub migration `20270101031700_session_ping_subagent`: whether a ping of a subagent's end was written already, delivered or not.
    Two partial indexes WHERE `delivered_at` IS NULL AND `attempts` IS DISTINCT FROM 0, built concurrently, hub migration `20270101180100_session_ping_open`, for the page of a device (`agent_hub.notifications.pings.undelivered_read`):
    `session_ping_open_kind` (the session, the kind on the page as an expression, `created_at`, `id`) and `session_ping_open` (the session, `created_at`, `id`).
    Each holds the session as an expression of its own, which only the read it is for names, so no statistics make the planner take another index (ADR-4685, "Bounds").
- Table: `device_ping_turn`
  - Columns: `device_id` PK, `round_at`, `turn_ends_at`, `from_ping` NULL, `to_ping` NULL
  - Notes: one row per device whose page of pings once left some out (ADR-4685 §4): where the last quarter of its page is in its round through all waiting pings.
    The round takes the pings written until `round_at`; the turn shows those after `from_ping` (NULL: from the first) and lasts at least until `turn_ends_at`; the next one goes on after `to_ping` (NULL: the round ends with this turn).
    Without a row a round begins; a read writes it only when the turn changes, in a transaction of its own after the read, and only over the turn it read.
    Class `cursor` of §2.10; the writer role has `SELECT`, `INSERT`, `UPDATE`; hub migration `20270101180000_device_ping_turn`.
- Table: `step_wake_cursor`
  - Columns: `id` PK (always 1), `looked_at`
  - Notes: one row, up to which transition the job `notifications.wake_steps` looked for the ends of subagents nobody told (ADR-4685), only moved forward; without it the job looks back an hour.
    Class `cursor` of §2.10; the writer role has `SELECT`, `INSERT`, `UPDATE`; hub migration `20270101012500_step_wake_ends`.
- Table: `notification`
  - Columns: `id` PK, `recipient_id`, `kind` CHECK in (`whiteboard.entry`,`task.idle`,`task.failed`,`task.attention`,`invite.accepted`,`rotation.required`,`agent.account_change`,`org.admitted`,`operator.request`,`device.needed`,`prompt.waiting_for_device`,`support.release`,`support.access`,`support.people`,`subscription.attention`,`task.reply` (ADR-351),`skills.failed` (ADR-433,
    hub migration `0098_skill_sets`),`monitor.alert` (ADR-940, hub migration `20261211141501_monitor`),`host.waiting` (ADR-904 stage S4b, hub migration `20261212145433_host_bridge_apps`), the kinds of work management (ADR-906 §9, hub migration `20261211180947_work_watchers`):
    `task.assigned`,`task.status`,`task.changed`,`task.mentioned`, written since work package WM-16a, and `task.due`,`sprint.state`,`task.agent_offer`,`automation.notice`, admitted for the packages of their data, which write no row of them before they register the kind (`agent_hub/<area>/notification_kinds.py`), `message.direct` (ADR-1050, hub migration `20261212154500_direct_messages`,
    which adds it to the kinds the check admits), and `milestone.at_risk`,`milestone.overdue`,`milestone.reached`
    (ADR-1049, hub migration `20261212151830_milestones`)), `org_id` (NULL only for `agent.account_change`, `operator.request` (ADR-079) and `subscription.attention` (SUB-NEED, hub migration 0052)), `wg_id` NULL, `task_id` NULL, `ref` NULL, `created_at`, `read_at` NULL
  - Notes: no content of a task; `ref` is made of IDs and fixed words, and only for `branch.red` and `branch.green` also of the names of a repository and a branch, in plain text (ADR-4979)
  - Kind `model.access_none`: admitted by hub migration `20261214221240_model_access_none` (2026-12-14), an organization-level row to an admin with the release of the organization's subscriptions as `ref` (NULL while nobody knows it).
  - Kind `deploy.attention`: admitted by hub migration `20261221150000_deploy_attention` (ADR-849 section 7), a row of the workgroup to a person asked to approve an open deploy request, once per request and person, with the `ref` `deploy:<target>:<request ID>`.
  - Kind `workgroup.merge_constraints`: admitted by hub migration `20261231123425_merge_constraints_notice` (ADR-1316 D-7), a row of the workgroup to an admin of the organization when the hub keeps no current merge constraints of the newest settings event,
    at most once per workgroup, settings event and cause (`wg_merge_constraints_state.told_seq`), with the `ref` `<cause>:<scope_seq>` (`stale` or `disputed`).
  - Kind `measuring.standstill`: admitted by hub migration `20261231083319_measuring_standstill` (ADR-2852), a row of the task the measuring runs belong to, to its assignee, else its owner, once per standstill of a run, with the run as `ref`.
  - Kind `measuring.standstill_over`: admitted by hub migration `20270101145900_measuring_standstill_over` (ADR-2852), a row of the same task and `ref` to whoever got the row of that standstill, once, when the run moved again or ended.
  - Kinds `branch.red`, `branch.green`: admitted by hub migration `20270101040000_core_branch_notice` (ADR-4979), an organization-level row to each person told of a red branch and of its end, each once per red phase, with the `ref` `<red phase>:<causes>:<owner>/<name>:<branch>`.
- Table: `direct_message` (hub migration `20261212154500_direct_messages`)
  - Columns: `id` PK (= `header.id`), `org_id`, `sender_id` (the sender person), `author_id` (the signer: the sender or one of its agents), `recipient_id` (CHECK ≠ `sender_id`), `reply_to` NULL, `thread_id` (`reply_to`'s thread, else `id`), `created_at` (the hub's receive time), `ct_bytes` (1–16384), `header` jsonb, `ct` bytea, `sig` bytea (64 bytes), `read_at` NULL
  - Notes: a direct message between two members of an organization (ADR-1050), sealed: the hub holds no key that opens it (`04-crypto.md` §4.19); never deleted or changed but for `read_at`, set once (the trigger `direct_message_kept`; E-66 does not demand that against a deletion by a person); no foreign keys
- Table: `push_key`
  - Columns: `id` PK CHECK = 1, `private_key` (32 bytes), `public_key` (65 bytes), `created_at`
  - Notes: the hub's VAPID key pair (RFC 8292), used for nothing but push; created by the hub on first use, no operator step (rule E-50; hub migration 0067)
- Table: `push_subscription`
  - Columns: `id` PK, `user_id` → `principal` ON DELETE CASCADE, `endpoint` UNIQUE (at most 2048 bytes), `service` CHECK in (`apple`,`google`,`mozilla`,`microsoft`), `p256dh` (65 bytes), `auth` (16 bytes), `lang` CHECK in (`de`,`en`), `created_at`, `updated_at`, `last_used_at` NULL
  - Notes: one row per browser a user allowed to receive push notifications; stored on the hub, so every device of the user lists and removes every one (rule E-50); at most 20 per user; deleted when the push service answers 404/410 (hub migration 0067)

### 2.7 Credentials and device requests

- Table: `credential`
  - Columns: `id` PK, `owner_id` (a user, or an organization for a company GitHub account, a subscription it owns, ADR-1892, its subscriptions of the second agent program, ADR-1882 as amended, or its KAS login, ADR-418 as amended), `owner_kind` CHECK in (`user`,`org`), `kind`, `version` int, `epoch` int, `header_text`, `ct`, `sig`, `created_at`, `updated_at`, `is_primary` bool (KOR-47),
    `address` NULL (exactly 496 characters), `address_epoch` NULL, `address_legacy` bool, `ended_version` integer NULL CHECK ≥ 1, `login_at` timestamptz NULL, `login_kept_version` integer NULL CHECK ≥ 1
  - Time of the login: while `login_kept_version` equals `version`, `login_at` is the time the login of the record was written, else `updated_at` is (hub migration `20270101102500_credential_login_at`, ADR-4686 section 3).
    A write that keeps the login (a new name, a new key, a transfer) carries the time along; a login needs no write of the two, because it raises `version`, as a write of a hub from before the migration does.
  - Logout: `ended_version` is the version of a subscription record that holds no login any more, because its owner logged out (hub migration `20261229090909_credential_ended_version`, ADR-1882 as amended on 2026-12-29).
    While it equals `version`, the record counts for no task that waits for an access; a write that keeps the login (a new name, a new key, a transfer) moves it along, and a login sets it NULL.
    NULL for a record from before the migration, and after a logout a hub from before it stored.
  - Address: a `claude_subscription` or `openai_subscription` record always holds the address of its account, sealed for its owner (ADR-1892 §6e, 04-crypto.md §4.4d, hub migration `20261227164000_subscription_owner_address`); CHECK `credential_address` refuses one without it and an address on another kind.
    Only records from before that migration carry the mark `address_legacy` instead, until the address is stored; the trigger `credential_address` refuses the mark on every other record, except to the table's owner, who restores a backup
  - Notes: at most one primary record per owner and kind (`UNIQUE (owner_id, kind) WHERE is_primary`), every record of a kind other than `github`, `claude_subscription`, `openai_subscription`, `mailbox` and `personal_rules` primary;
    several `github` records per owner (GitHub identities, ADR-078), up to 200 `claude_subscription` records per user (KOR-69, hub migration `0033_subscriptions`, ADR-090: further ones never primary;
    40 until 2026-12-04) and as many `openai_subscription` records (hub migration `20261227160000_subscription_org_use`, ADR-1882 as amended on 2026-12-27: a new one never primary by its ID, the first one stored by its kind is),
    up to 200 `mailbox` records per user (100 until 2026-12-04) (KOR-74, hub migration `0040_mailboxes`, ADR-099: the first one primary, further ones never) and up to 200 `personal_rules` records per user (hub migration `0075_personal_rules_per_workgroup`, ADR-478 §3:
    the general record primary, a record of one workgroup never), one `dfx_debug` record per user (DBG-01, hub migration `0046_dfx_debug`, ADR-110),
    one `kas` record per user from before the owner decision of 2026-12-23 (the KAS login of `subscriptions mailbox --from-kas`, hub migration `0061_kas_credential`; with both switches `org_kas` and `org_subscriptions` on no user stores a new one, and its owner moves it to the organization, ADR-418 as amended),
    one `cloudflare_pages` record per user (the Cloudflare Pages token, CFP-01, hub migration `0090_cloudflare_pages_credential`,
    ADR-524), one `telegram_bot` record per user (the user's Telegram bot of the hosted orchestrator, hub migration `0099_telegram_bot`, which also admits the kind in `credential_notice`; ADR-706);
    one record per user of each kind `orchestrator_mission`, `orchestrator_repositories`, `orchestrator_instructions` and `orchestrator_state`: the mission every orchestrator of the user shares (04-crypto.md §4.4, 11-agent-access.md §8.4), which no device is noticed of;
    the records of an organization by the check `credential_org_check`: its company `github` records and its `claude_subscription` records never primary (hub migration `20261221110000_subscription_transfer`, ADR-1892),
    and its `openai_subscription` records, its subscriptions of the second agent program: at most one primary (hub migration `20261221215857_org_program_subscription`, ADR-1882 as amended on 2026-12-21),
    and further ones never primary (hub migration `20261224093007_org_program_subscriptions`, ADR-1882 as amended on 2026-12-24), created only while the switch `org_program_subscriptions` is on; at most 200 records per organization of each of the two kinds, the primary one included, counted apart (owner decision of 2026-12-24, ADR-1882 as amended on 2026-12-27),
    and at most one primary `kas` record, its KAS login of the mail provider (hub migration `20261224120548_org_kas`, ADR-418 and ADR-1892 as amended on 2026-12-23; a user's record moved there keeps its row and ID);
    on disconnect the live row is deleted (only mutable content table);
    its metadata stays in `row_history` (E-66, §2.10) and `ct` is never kept, except for a `personal_rules` record and the records of the shared mission (`orchestrator_*`), the user's own texts, kept sealed; nothing reads the kept row, so the record stays unusable
  - Index `credential_owner_kinds` (`owner_id`, `kind`) (rule E-87, hub migration `20261217172331_quota_push_indexes`): an owner's subscription records by kind, which the election of the polling device joins (`agent_hub.usage.polling._ELIGIBLE_OWNERS`), not every stored record.
- Table: `model_retry_due` **(new, [ADR-2431](../adr/2431-multi-session-routes-place-after-the-answer.md))**
  - Columns: `owner_id` PK (a user, or an organization whose subscription was written), `written_at`, `done_at` NULL, `writes` bigint DEFAULT 0, `after_at` DEFAULT 1970-01-01 UTC (older than every task; a finite time the backup export and restore carry), `after_id` DEFAULT the zero UUID,
    `raised_ids` uuid[] DEFAULT empty, `failures` integer DEFAULT 0, `due_at` NULL, `kinds` jsonb DEFAULT `{}` CHECK an object (hub migration `20261227164632_model_retry_kinds`); writer grants SELECT, INSERT, UPDATE (no DELETE).
    `after_at` and `after_id` are the `(state_at, id)` of the last task a pass of the row handled, the cursor of its next pass, moved only forward; `raised_ids` the tasks whose attempt raised in a pass of the row (at most 20 before the walk stops), `due_at` the end of its back-off (60 s, doubled with every retry) and `failures` the retries of those tasks that raised again.
  - Keys: index (`owner_id`) WHERE `done_at` IS NULL (`model_retry_due_open`)
  - Notes: since hub migration `20261224160512_model_retry_due`: the open mark of a model credential write that left tasks of its owner that failed for want of an access for after its answer (ADR-079 §4 as amended by ADR-2431), one row per owner.
    The write (`agent_hub.sessions.model_retry.after_credential`) continues at most two such tasks itself and, under the owner's advisory lock in its own transaction, upserts the row exactly when a further task waits (`written_at` the newest write, `writes` one higher, `done_at` NULL); a write that leaves none marks an open row done.
    A login of a person's own subscription, written by its ID (`after_own_record`), and one of an organization's subscription (`after_org_credential`, for each member with a waiting hosted orchestrator) only upsert the row, while such a task waits.
    `kinds` names each credential kind written since the mark opened with the time of its newest write, so a pass continues only the tasks a written kind serves (`agent_hub.sessions.model_kinds`).
    The newest write's kind carries `written_at`, so a `written_at` that is the time of no kind is the write of a hub from before the column and stands for the first program's kinds at that time.
    The object is empty once the row is done.
    The scheduler's worker (`continue_later`) and the job `scheduler.reschedule` (`catch_up`, at most 20 open rows per pass from the partial index) continue the owner's tasks whose newest main session failed before `written_at`, at most 20 per pass from the cursor (the worker queues the owner again while more remain).
    A row waiting for its back-off costs a pass one read; after it, a pass retries only the tasks of `raised_ids`, and after the third retry that raised again they are given up until the next write.
    They set `done_at` only when no task remains after the cursor, `raised_ids` is empty and `writes` is still the one they read; a write that leaves tasks resets the cursor, `raised_ids`, `failures` and `due_at`.
    No other write of a credential (a key rotation, an org-owned subscription moving to a user, the re-seal of an org's key) writes it.
    Never deleted (E-66).
- Table: `github_default`
  - Columns: (`scope` CHECK in (`org`,`wg`), `scope_id`) PK, `identity_id` → `credential.id` ON DELETE CASCADE, `set_by`, `set_at`
  - Notes: default GitHub identity of an organization or workgroup (KOR-47); only company records of that organization, for a workgroup one enabled for it, never in a private organization (ADR-113)
- Table: `github_enablement`
  - Columns: (`identity_id` → `credential.id` ON DELETE CASCADE, `wg_id`) PK, `set_by`, `set_at`; index (`wg_id`)
  - Notes: the workgroups of its organization a company GitHub record is enabled for (ADR-113, hub migration 0060): only there may a task choose it, a workgroup make it its default and the organization's default act; set by an admin of the owning organization, never in a private organization; the migration enables every record a default or a task choice named
- Table: `logs_release`
  - Columns: `wg_id` PK, `org_id`, `enabled`, `set_by`, `set_at`; index (`org_id`)
  - Notes: the workgroups whose sessions may query the production logs (ADR-775 §3, hub migration `0106_production_logs`): released while `enabled` is true; an admin of the workgroup's organization switches it on and off, the row stays and names the last change (`set_by`, `set_at`, rule E-66); none by default
- Table: `host_bridge`
  - Columns: `user_id` PK, `agent_id`, `enabled`, `switched_at`, `seen_at` NULL
  - Notes: the user's laptop bridge (ADR-904 §4, stage S4a, hub migration `20261212012623_host_bridge`): switched on or off by an agent of the user (`agent-platform host on|off`), `seen_at` the bridge's last poll; it counts as connected while `enabled` and `seen_at` at most 60 s old.
    The row stays (E-66)
- Table: `host_release`
  - Columns: (`user_id`, `wg_id`) PK, `org_id`, `enabled`, `set_at`; index (`wg_id`)
  - Notes: the workgroups a user released the own laptop bridge to (ADR-904 decision 13: only workgroups of the user's private organization where the user alone writes, checked at the release and at every use); taking it back keeps the row
- Table: `host_request`
  - Columns: (`operation_id`, `attempt` 1–4) PK, `type` (`host.exec`, `host.file`; since hub migration `20261212145433_host_bridge_apps` also `host.applescript` and the six `host.browser.*`), `org_id`, `wg_id`, `task_id`, `session_id`, `device_id`, `owner_id`, `agent_id` NULL, `state` (`waiting`, `taken`, `answered`, `failed`), `outcome` NULL, `sealed` jsonb NULL, `created_at`, `take_by`,
    `taken_at` NULL, `finished_at` NULL; indexes (`owner_id`, `created_at`) WHERE open, (`task_id`, `created_at` DESC)
  - Notes: one row per attempt of a host operation the hub admitted: who and where, the state, the outcome (`ok` or a reason, never a text of the laptop); `sealed` is no longer written since the owner decision of 2026-12-12 (the hub stores no file contents: the device's sealed parameters and the bridge's sealed answer pass through the hub's memory only, `agent_hub.hostbridge.relay`;
    rows written before keep theirs, E-66), so the hub holds no command, path, input or output; a request not taken by `take_by` ends `host_offline`, one not answered within 900 s `timeout`.
    Never deleted
- Table: `auto_merge_release`
  - Columns: `wg_id` PK, `org_id`, `enabled`, `identity_id` uuid NULL, `set_by`, `set_at`; index (`org_id`)
  - Notes: the auto-merge switch of a workgroup with its merge account (ADR-695 §10 point 1, hub migration `20261211124936_auto_merge`): `identity_id` a company GitHub record of the organization enabled for the workgroup (ADR-681, ADR-113); nothing merges unless `enabled` is true and the record still is such a record;
    an admin of the organization switches it (`PUT /v1/workgroups/{wg}/auto-merge`), the row stays and names the last change (rule E-66); without a row the switch is on and names no merge account (owner decision of 2026-12-14, ADR-695 "merge by default": the switch is the emergency stop)
- Table: `wg_hub_leads`
  - Columns: `wg_id` PK, `org_id`, `enabled`, `set_by`, `set_at`; indexes (`org_id`) and (`wg_id`) WHERE `enabled`
  - Notes: whether the hub leads the pull requests of the workgroup (ADR-1417, addendum "Whether the hub leads is a setting of the workgroup", migration `20261228084800_wg_hub_leads`): on while `enabled` is true, off without a row; an admin of the organization switches it (`PUT /v1/workgroups/{wg}/hub-leads`), the row stays and names the last change (rule E-66), every update kept in `row_history`
- Table: `coordinator_figures`
  - Columns: `id` PK, `org_id`, `wg_id`, `question` text (SHA-256 of the tasks and the period), `tasks` uuid[] (1 to 50), `since`, `until`, `asked_by`, `asked_at`, `state` (`asked`, `computed`, `failed`), `attempts` smallint, `computed_at` timestamptz NULL, `figures` jsonb NULL;
    UNIQUE (`wg_id`, `question`) WHERE `state = 'asked'`; indexes (`wg_id`, `question`, `asked_at` DESC) and (`asked_at`, `id`) WHERE `state = 'asked'`
  - Notes: a question for the figures of the pull request process of named tasks and its answer ([coordinator-figures.md](../coordinator-figures.md), migration `20261231080000_coordinator_figures`): asked by `POST /v1/workgroups/{wg}/coordinator-figures`, answered by the job `coordinator.figures`.
    The answer holds figures, IDs of tasks, repositories with numbers of pull requests, commit IDs and codes, never a text of a person; the row stays (rule E-66), every update kept in `row_history`
- Table: `auto_merge_order`
  - Columns: `id` PK, `org_id`, `wg_id`, `person_id`, `repo` text (lower case `owner/name`), `base` text (never `staging` or `main`), `until` timestamptz NULL, `set_by`, `set_at`, `ended_by` uuid NULL, `ended_at` timestamptz NULL (both or neither); indexes (`wg_id`, `set_at` DESC, `id` DESC) and the open orders (`wg_id`, `person_id`, `repo`)
  - Notes: a merge order of a person (ADR-1433, hub migration `20261216200512_auto_merge_orders`): the hub merges every pull request of the tasks of `person_id` in `repo` into `base`, opened before `until`, once the mechanical conditions of auto-merge hold, without a class (`agent_hub.automerge.orders`).
    An admin of the organization sets and ends it, never a session but the admin's hosted orchestrator for the admin (ADR-1528); at most 50 open per workgroup; ended, never deleted (rule E-66), every update kept in `row_history`
- Table: `merge_grant`
  - Columns: `id` PK, `org_id`, `wg_id`, `person_id`, `repo` text (`owner/name` in lower case; used only within the organization's scope), `base` text (1-255 of `[A-Za-z0-9._/-]`, as typed), `release` boolean (true exactly when `lower(base)` is `staging` or `main`), `until` timestamptz NULL, `set_by`, `set_at`, `revoked_by` uuid NULL, `revoked_at` timestamptz NULL (both or neither);
    indexes (`wg_id`, `set_at` DESC, `id` DESC), the revoked ones of it (hub migration `20261227134100_merge_list_ended`) and the open grants (`wg_id`, `person_id`, `repo`, `base`)
  - Notes: a merge grant (ADR-1660 section 1, hub migration `20261218170000_merge_requests`): deny by default, `person_id` may request merges of pull requests of `repo` into exactly `base` until `until` (`agent_hub.merging.grants`).
    An active admin or a live merge manager of the organization (`merge_manager`) sets and revokes it, never a session but that person's hosted orchestrator (ADR-1528, owner decisions of 2026-12-18 and 2026-12-29).
    An active admin needs none for their own request into a base that is no release branch.
    At most 200 are open per workgroup; a grant stays valid when its setter stops being a manager; revoked, never deleted (rule E-66), every update kept in `row_history`
- Table: `merge_request`
  - Columns: `id` PK, `org_id`, `wg_id`, `repo` text (`owner/name` in lower case, a repository the hub keeps for the organization, listed and coordinated), `number` integer (> 0), `base` text (1-255 of `[A-Za-z0-9._/-]`), `head_sha` text (40 or 64 lower-case hex), `actor_kind` (`user`, `hub`), `actor_id` uuid NULL (a person's only),
    `origin` (`api`, `auto_merge`, `merge_order`, `coordinator`, `release`, `records_outside`, `owner`), `grant_id` uuid NULL (a person's),
    `person_act` uuid NULL (the `person_act` whose merge the person's own account writes, hub migration `20261228123000_person_acts`, ADR-3726; no foreign key, because `person_act` names the release request, which names its merge request),
    `order_id` uuid NULL, `policy_version` text NULL (1-128 octets), `idempotency_key` text (8-64 of `[A-Za-z0-9_-]`),
    `state` (`queued`, `running`, `merged`, `refused`, `cancelled`, `failed`), `reason` text NULL (1-40 of `[a-z_]`), `cancel_requested` boolean, `attempts` integer (0-10), `lease_until` and `claim_id` (both exactly while `running`),
    `merge_sha` text NULL (40 or 64 lower-case hex, exactly when `merged`), `created_at`, `updated_at`, `ended_at` NULL (exactly when ended),
    `enqueued_at` timestamptz NULL (while it waits in its base's merge queue, ADR-1660 section 4), `looked_at` timestamptz NULL (the executor's last look at it there; a bump column of its row history),
    `unconfirmed_at` timestamptz NULL (when its wait after a refusal that may hide a merge began, set once, hub migration `20261229183000_merge_request_unconfirmed_at`; on a person's own merge in place of a request a cancel stopped, when that wait began, so GitHub's refusal waits for the facts first, ADR-1660 section 2),
    `waits_for` uuid NULL (the `base_take` a queued request waits for), `facts_since` timestamptz NULL (from when its wait for the facts of its head counts after such a wait, or after it was taken up again once the workgroup's merge constraints were current, ADR-1316 D-7)
    and `base_since` timestamptz NULL (from when its bounded wait for a base merge that cannot be ordered yet counts), all of hub migration `20261231040500_base_take`,
    `written_at` timestamptz NULL (when the executor last let a write of its merge go out, before the first one its `created_at` since its first claim, NULL where that is not known, hub migration `20270101221700_merge_request_written_at`, ADR-1660 section 4 note 21),
    `blockers` text[] NULL (exactly when `refused` and kept: 1-20 codes of `[a-z0-9_]`, every rule that blocked the head in the order of the assessment, else the one reason; ADR-1822);
    `actor_kind` is `user` exactly when `actor_id` is set, a person's request has the origin `api` or `release` and a `grant_id` or a `person_act`, or neither with the origin `api` into a base that is not `staging` or `main` (an admin's, hub migration `20261229150000_admin_merge_request`), a request of the hub never the origin `api`;
    unique indexes of one live request per (`org_id`, `repo`, `number`), one running request per (`org_id`, `repo`, `base`) and one key per (`wg_id`, `actor_id`, `idempotency_key`) of a person and (`wg_id`, `origin`, `idempotency_key`) of the hub;
    indexes (`wg_id`, `created_at` DESC, `id` DESC), the live ones of it, the ended ones of it (hub migration `20261227134100_merge_list_ended`), the queued ones per (`org_id`, `repo`, `base`, `created_at`, `id`) and per (`org_id`, `repo`, `base`, whether enqueued, `created_at` or for an enqueued one `looked_at`, `id`),
    (`lease_until`) of the running ones, (`person_act`) of the queued ones that have one, (`wg_id`, `idempotency_key`) of the hub's requests refused with `workflows_permission_missing` (`merge_request_workflows_refused`, hub migration `20261228225500_auto_merge_state_refused`, read by `agent_hub.automerge.granted`),
    (`org_id`, `repo`, `base`, `created_at`, `id`) of the queued ones of the executor that wait for the hub's facts after a refusal that may hide a merge (`merge_request_waiting`, hub migration `20261230013000_merge_request_waiting`, read by `agent_hub.merging.executor._settle_waiting`)
    (`created_at`, `id`) of the queued ones of the executor with an attempt outside the merge queue (`merge_request_tried`, hub migration `20261230093000_merge_request_tried`, read in windows by `agent_hub.merging.executor._settle_tried`)
    (`wg_id`, `ended_at`, `id`) of the ones people ordered that were refused only for the workgroup's merge constraints (`merge_request_held`, hub migration `20261231214900_merge_request_held`, read by `agent_hub.merging.resume`)
    and (`org_id`, `repo`, `number`, `head_sha`) of the merged ones, not unique since older rows may hold two records of one merge (`merge_request_merged_head`, hub migration `20261230121000_merge_request_merged_head`, read by `agent_hub.merging.requests._MERGED_AT`, ADR-1660 note 15)
    and (`org_id`, `repo`, `base`, `ended_at` DESC) of the merged ones (`merge_request_merged_base`, hub migration `20261231141500_merge_request_merged_base`, read by `agent_hub.merging.basetake`)
  - Notes: one pinned merge (ADR-1660 sections 2 to 4, `agent_hub.merging.requests`, `agent_hub.merging.executor`): asked by a person under a grant, by an admin without one, or by the hub's own paths, carried out by the hub's single executor, which claims it under `claim_id` (its fencing token) and a lease; ended, never deleted (rule E-66), every update kept in `row_history`
    A request with a `person_act` is never claimed: the central executor writes that merge with the person's own account, and the job `personacts.settle` ends the request (`agent_hub.personacts.settle`)
- Table: `base_take`
  - Columns: `id` PK, `org_id`, `pull_id` → `core_pull`, `request_id` (the `merge_request` it was ordered for), `repo` text (`owner/name` in lower case), `number` integer (> 0), `base` text (never `staging` or `main`), `head_sha`, `base_tip` and `merge_base` (40 lower-case hex),
    `common` text[] (the first 1-20 files both sides changed), `own` text[] NULL (the 1-300 files of the pull request, null where it has more), `round` integer (1-3), `state` (`sent`, `unsent`, `refused`), `reason` text NULL (1-40 of `[a-z_]`, null exactly when `sent`), `taken_at`, `held_until`, `sent_at` timestamptz NULL (when the check right before the send marked the row used for its one call);
    unique (`pull_id`, `head_sha`, `base_tip`), index (`org_id`, `repo`, `base`, `held_until`) of the sent ones
  - Notes: one merge of the base into the head of a finished pull request the hub ordered at GitHub (ADR-1660 section 4, "The base is taken in", hub migration `20261231040500_base_take`, `agent_hub.merging.basetake`), written before the call and never sent twice.
    It holds the place of its base for at most 30 minutes; paths and SHAs only (rule E-67), never deleted (rule E-66), every update kept in `row_history`
- Table: `merge_freeze`
  - Columns: `org_id` PK, `frozen` boolean, `set_by`, `set_at`
  - Notes: the emergency stop of every merge of an organization (ADR-1660 section 6, `agent_hub.merging.freeze`): an active admin or a live merge manager of the organization (`merge_manager`) freezes and thaws, never a session; every member reads it.
    It holds no text; the row is overwritten, never deleted (rule E-66), every update kept in `row_history`
- Table: `release_overview`
  - Columns: (`org_id`, `number`) PK, `head_sha`, `base_sha` (40 lower-case hex), `contained` integer[] (the numbers of the pull requests, at most 1000, the newest first), `contained_total`,
    `migrations` jsonb (an object: names by series), `switches` text[], `read_at` timestamptz (these seven all or none), `read_error` text NULL (1-64 of `[a-z0-9_]`) and `error_at` timestamptz NULL (both or neither),
    `required` text[] NULL and `rules_read_at` timestamptz NULL (both or neither: the checks GitHub requires on `main`, `agent_hub.release.rules`), `rules_error` text NULL (as `read_error`) and `rules_error_at` timestamptz NULL (both or neither)
  - Notes: what one release pull request `staging` -> `main` of `dfxswiss/agent` brings, for exactly one pair of its head and the head of `main` (ADR-1821 section 12, hub migration `20261224111936_release_page`, `agent_hub.release.overview`).
    Numbers and names only, never a file's text; titles come from `core_pull`.
    The job `release.overview` overwrites it, never deleted (rule E-66), every update but one of its times kept in `row_history`
- Table: `release_exception` [AO]
  - Columns: `id` PK, `approval_id` UNIQUE (the approval it was given with: a row of `release_approval`, or of `release_approval_again` for one given again), `release_id` → `release_request`, `org_id`, `wg_id`, `person_id`, `number` integer (> 0), `head` text (40 lower-case hex),
    `checks` jsonb (an array of 1-50 `{name, state}`), `role` text (`admin`), `rules_read_at` timestamptz, `at`; index (`release_id`)
  - Notes: the deliberate exception of an admin of the organization (`role`) for the checks of exactly `head` that did not pass and that GitHub did not require at the read `rules_read_at`, given with exactly one verified release approval and written in its transaction (ADR-1821 section 12, hub migration `20261224111936_release_page`, `agent_hub.release.exception`)
- Table: `ci_start`
  - Columns: `id` PK, `org_id`, `wg_id`, `repo` text (`owner/name` in lower case, a listed and coordinated repository of the organization, or one it does not list whose pull request `pull_record_pull` keeps), `number` integer (> 0), `head_sha` text (40 or 64 lower-case hex),
    `checks` text[] (0-20 check names of `[a-z0-9][a-z0-9_-]{0,39}`; a new start names at least one, and one that names a heavy check is not stored where the head's facts name it heavy, else ends `refused`; only a row from before ADR-4552 may be empty, which meant every heavy check),
    `rerun` boolean (default false; true runs the named checks, at least one, again whatever their end was and always has an `actor_id`, hub migration `20261228231658_ci_start_rerun`),
    `past_review` boolean (default false; true: the Review 1 of the head was missing and an admin passed over it, always with an `actor_id` and never with `rerun`, hub migration `20261230054312_ci_start_past_review`),
    `unserved_by` uuid NULL (the first device whose CI controller reported that it does not serve the repository; the start stays open, the same migration),
    `by_admin` boolean (default false; true: only the role of an admin of the organization let the member ask, the same migration),
    `waiting` text NULL (`head_not_synced`: an open start waits until the controller's poll follows the head, the same migration; its `archive_not_synced` is written no more and reads null),
    `actor_id` uuid NULL (the member who asked; null when the hub ordered the start itself, hub migration `20261227174500_ci_start_by_hub`),
    `state` (`open`, `taken`, `refused`, and since hub migration `20261228104500_ci_start_ended` `not_open`, `not_the_head`, `expired`), `reason` text NULL (`unknown_check`, `other_workgroup`, `not_from_session` or `pull_request_left`; exactly when `refused`), `created_at`,
    `ended_at` NULL (exactly when no longer `open`), `device_id` uuid NULL (when `taken` or `refused`: the device whose CI controller ended it),
    `by_hub` boolean (default false; true: the hub's own CI controller ended it and no device is named; `taken` and `refused` have exactly one of the two, hub migration `20261230133000_hub_ci_controller`);
    partial indexes of the open starts (`wg_id`, `created_at`, `id`) and (`org_id`, `repo`, `number`, `head_sha`) WHERE `state` = 'open', index (`wg_id`, `repo`, `number`, `created_at` DESC, `id` DESC)
  - Notes: a start of the checks of a pull request head as a platform action (docs/platform/pull-request-records.md, "The comments end"; hub migration `20261223180000_ci_start`, `agent_hub.cistart`, feature `ci_start_action`), beside the comment command `/agent-ci run` (ADR-889).
    A member with write rights in the workgroup or an admin of the organization asks for it ([ADR-4463](../adr/4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md)), and the hub answers at once.
    A CI controller of a device assigned to the workgroup takes it once with one conditional update (`taken`) and starts the checks as for the comment, or ends it `refused` with its `reason`.
    The hub orders one itself for a reviewed head whose light checks have not begun (job `cistart.owed`, [ADR-3419](../adr/3419-the-hub-starts-the-light-checks-a-controller-owes.md)).
    Its `checks` are the names the hub knows the light checks by; the controller starts the light checks of the base's definition for it and never a heavy one, and only one from before the device's list `automatic` starts these names.
    An open start reads `not_open` once its pull request closed, `not_the_head` once its head was pushed over (both from `core_pull` or `pull_record_pull`) and `expired` after one hour; the job `cistart.ended` stores that state as its end, every minute for at most 100 starts.
    Ended, never deleted (rule E-66), every update kept in `row_history`
- Table: `workflow_run_request`
  - Columns: `id` PK, `org_id`, `repo` text (`owner/name` in lower case, a repository the hub keeps, listed and coordinated), `action` (`start`, `rerun`), `workflow` text (the file name below `.github/workflows/`), `branch` text, `number` integer NULL (the open pull request whose head branch it is), `head_sha` text, `heavy` boolean,
    `run_id` bigint NULL, `run_attempt` integer NULL and `failed_only` boolean NULL (all three exactly for a `rerun`), `made_run_id` bigint NULL (the run GitHub's answer to a `start` named),
    `actor_id` uuid NULL, `red_cause_id` uuid NULL (→ `core_branch_red_cause`; exactly one of the two, hub migration `20270101035000_core_branch_repair`),
    `agent_id` uuid NULL (the user's agent that asked), `lead_agent` uuid NULL and `lead_name` text NULL (the orchestrator that asked, as `orchestrator_lead` names a holder), `idempotency_key` text (UNIQUE with `org_id` and `actor_id`),
    `state` (`queued`, `claimed`, `sent`, `refused`, `unsettled`), `reason` text NULL (exactly when `refused` or `unsettled`), `created_at`, `claimed_at` NULL, `ended_at` NULL (exactly when ended);
    UNIQUE (`org_id`, `repo`, `head_sha`, `workflow`) WHERE `red_cause_id` IS NOT NULL; partial indexes of the queued (`created_at`, `id`), the claimed (`claimed_at`, `id`), the not refused requests of a branch (`org_id`, `repo`, `branch`, `created_at` DESC) and the runs made (`made_run_id`)
  - Notes: a user's start or re-run of a permitted GitHub workflow by the hub (contracts/changes/WORKFLOW-RUNS.md; hub migration `20261226100904_workflow_run_request`, `agent_hub.workflowruns`).
    With `red_cause_id` it is the hub's own re-run of the failed jobs of a light check for a red branch, one per commit and workflow ([ADR-4983](../adr/4983-the-hub-orders-the-repair-of-a-red-branch.md)).
    The job `workflowruns.send` commits the claim before its call to GitHub, so a request is sent at most once; a call without a usable answer ends `unsettled` and is never sent again.
    A claim whose write sent nothing because GitHub's answer no longer decides on the repository goes back to `queued` with `claimed_at` NULL (ADR-2842).
    Of the run a start made only the ID GitHub named is written here; what became of it is read from `gh_workflow_run`.
    Ended, never deleted (rule E-66), every update kept in `row_history`
- Table: `workflow_run_outside`
  - Columns: `id` PK, `org_id`, `repo` text (`owner/name` in lower case, a repository the hub does not coordinate but the organization's installation reaches),
    `workflow` text NULL (the file name below `.github/workflows/`), `branch` text NULL and `head_sha` text NULL (each NULL where the mirror held none), `run_id` bigint,
    `run_attempt` integer NULL (the attempt the re-run follows, as the mirror held it at the request, else at the claim: a newer one ends the request `run_changed`), `failed_only` boolean, `actor_id`, `agent_id` uuid NULL, `idempotency_key` text (UNIQUE with `org_id` and `actor_id`),
    `state`, `reason`, `created_at`, `claimed_at` and `ended_at` as in `workflow_run_request`; partial indexes of the queued (`created_at`, `id`) and the claimed (`claimed_at`, `id`)
  - Notes: an admin's re-run of a workflow run in a repository the hub does not coordinate ([ADR-3800](../adr/3800-re-run-of-workflow-runs-in-every-repository.md); hub migration `20261228190500_workflow_run_outside`, `agent_hub.workflowruns.outside`).
    The job `workflowruns.send` sends it as the requests of `workflow_run_request`.
    Only the user who asked and the admins of the organization read it.
    The hub code before the migration shows and sends every row of `workflow_run_request`; it never names this table, so after a rollback a request here stays hidden and unsent, and the newer code ends it `expired`.
    The trigger `workflow_run_key` (before insert, on this table and on `workflow_run_request`) refuses an `idempotency_key` of the same `org_id` and `actor_id` the other table holds, also for that hub code; a restore passes it.
    Ended, never deleted (rule E-66), every update kept in `row_history`
- Table: `release_canary`
  - Columns: `task_id` PK, `release_id` UNIQUE (→ `release_request`), `org_id`, `wg_id`, `person_id` (the approving person who created the task), `state` (`waiting`, `passed`, `failed`, `ended`), `reason` text NULL (1-40 of `[a-z_]`, exactly when `failed` or `ended`),
    `device_id` uuid NULL, `commit_sha` text NULL and `bound_at` timestamptz NULL (all three or none: the device and release commit the rollout named), `base_sha` text NULL (the canary branch's head kept at the binding), `head_sha` text NULL (exactly when `passed`),
    `seen_sha` text NULL, `seen_parents` text[] NULL (at most 3) and `seen_signature` text NULL (all three or none: the branch's head the job read last, its parents and GitHub's state of its signature), `read_at` timestamptz NULL (when that read began), `read_error` text NULL and `error_at` timestamptz NULL (both or neither: a read that failed since),
    `stopped_at` timestamptz NULL, `created_at`, `updated_at`;
    partial index of the waiting ones (`created_at`, `task_id`)
  - Notes: the canary task of a release request (ADR-1821 section 13, hub migration `20261224114757_release_canary`, `agent_hub.release.canary`).
    While it is `waiting`, the scheduler gives the task only the bound device (`agent_hub.scheduler.canary`); every end closes the task in the same transaction.
    The job `release.facts` alone reads the branch at GitHub; the binding and the result use the row (rule E-93).
    Bound once and ended once, never deleted (rule E-66), every update kept in `row_history` except one that changes only `read_at` or `error_at`
- Table: `release_review_run`
  - Columns: `task_id` PK, `org_id`, `wg_id`, `repo_id` (→ `core_repo`), `number`, `type` (`release_review`, `security_review`), `base` text, `base_sha`, `head_sha` and `from_sha` text (full SHAs: the tip of the base, the reviewed head and the start of the reviewed range),
    `builds_on` uuid NULL (the task of the earlier security review; only for a security review), `person_id` (who started it), `state` (`running`, `passed`, `failed`, `ended`), `reason` text NULL (1-40 of `[a-z_]`, exactly when `ended`),
    `findings` smallint NULL and `record_id` UNIQUE NULL (→ `pull_record`), both exactly when `passed` or `failed`, no finding when `passed`,
    `closing` boolean (only when `ended`: its task is still to be closed), `created_at`, `updated_at`,
    `posted_at` timestamptz NULL (only with a record; hub migration `20261226121000_release_review_posted`);
    unique (`repo_id`, `number`, `head_sha`, `type`) WHERE `state` = `running` (`release_review_running`), index (`repo_id`, `number`, `type`, `created_at` DESC, `task_id` DESC),
    partial index `release_review_run_closing` (`updated_at`, `task_id`) of the `closing` ones,
    partial index `release_review_run_head` (`repo_id`, `head_sha`, `type`, `updated_at` of a failed and `created_at` of a passed one DESC, `state`, `task_id` DESC) of the `passed` and `failed` ones (hub migration `20261227000500_release_review_run_head`)
  - Notes: a release or security review of a release pull request `staging` -> `main` a person started (hub migration `20261226105959_release_review_run`, `agent_hub.release.review_runs`, [pull request records](../pull-request-records.md), "How a release is recorded"); not `release_review`, the GitHub approval of a release approval.
    At most one of a type runs per head; its result is the release record of its main session, stored in the same transaction.
    `posted_at` is the time of the pass in which GitHub took the status with its result; the job `release.records` writes it (`agent_hub.release.record_status`).
    That a running review is unfinished is read from its task and never stored; `ended` when a person started another in its place.
    That start sets `closing`; the job `release.review_close` closes the task and clears it (`agent_hub.release.review_close`).
    Never deleted (rule E-66), every update kept in `row_history`
- Table: `release_total` ([KONZEPT E-101](../KONZEPT.md#e-101), hub migration `20270101203000_release_total`)
  - Columns: (`person_id`,`repo`,`number`) PK, `repo` text (`owner/name` in lower case), `reviews` integer (above 0), `places` integer, `until` timestamptz NULL (the earliest end of a grant counted in `places`, partial index)
  - Notes: the totals `GET /v1/me/release-reviews` names beside its rows: the person's organizations that keep the release, and the workgroups of the person's live grants in them (`agent_hub.release.totals`).
    The job `release.totals` counts the marked persons and those with an ended grant, one process at a time.
    The commit of a change wakes it (`hub_job_wake`), it waits for the earliest `until`, and after each count it sends the persons the frame `pulls`; its pass every 60 s is only the safety net.
    While a mark of the person or of one of their organizations stands an answer names no total (null), and that of the grants not from `until` on.
    History class `3c`, not exported.
- Table: `release_total_due` (same migration)
  - Columns: `id` bigint identity PK, `person_id` uuid NULL, `org_id` uuid NULL (every member of it; both NULL: everybody), an index on each; the writer may read and delete
  - Notes: a mark per change that moves such a total, inserted in the change's own transaction by the triggers `<table>_release_total*` of `org_member`, `wg_access` and `merge_grant` (the person) and of `wg`, `core_repo`, `core_pull` and `core_pull_facts` (the organization), enabled always, so also in a restore.
    The trigger also wakes the job with that commit.
    The job removes the marks it read in the transaction of its count; a change that commits meanwhile keeps its own.
- Table: `release_update`
  - Columns: PK (`release_id` → `release_request`, `device_id`), `org_id`, `wg_id`, `commit_sha`, `state` (`ordered`, `started`, `done`, `failed`), `reason` text NULL (1-64 of `[a-z0-9_]`, exactly when `failed`), `exit_status` integer NULL (0-255), `runner_sha` text NULL (only when `done`: the release the device reports for its runner; no check reads it), `ordered_at`, `updated_at`;
    partial index `release_update_open` (`device_id`) of the open ones
  - Notes: the update of one runner device in a production rollout (ADR-1821 section 14, hub migration `20261225105448_release_update`, `agent_hub.release.update`).
    Ordered by the operator command `agent-hub release update`, served to exactly that device and ended by its report or by the command's time limits.
    One row per request and device, never deleted (rule E-66), every update kept in `row_history`
- Table: `merge_manager`
  - Columns: `id` PK, `org_id`, `person_id`, `set_by`, `set_at`, `ended_by` uuid NULL, `ended_at` timestamptz NULL (both or neither);
    unique index of one live manager per (`org_id`, `person_id`) WHERE `ended_at` IS NULL, indexes (`org_id`, `set_at` DESC, `id` DESC) and the ended ones of it (hub migration `20261227134100_merge_list_ended`)
  - Notes: a merge manager of an organization (ADR-1660 amendment of 2026-12-18, hub migration `20261218190121_merge_managers`, `agent_hub.merging.managers`): the right to set and revoke merge grants and to freeze and thaw merges for a member who is no admin; every active admin has it by the role, without a row (amendment of 2026-12-29).
    An admin of the organization appoints and ends one, never a session; the person is an active member, and a live manager holds the right only while still an active member; at most 100 live per organization.
    Ending a manager ends no grant the manager set; ended, never deleted (rule E-66), every update kept in `row_history`
- Table: `org_merge_owner`
  - Columns: PK (`org_id`, `person_id`), `set_by`, `set_at`, `ended_at` timestamptz NULL (NULL or equal to `set_at`)
  - Notes: a person whose finished pull requests the hub merges at once (ADR-695 addendum of 2026-12-28, hub migration `20261228161500_org_merge_owner`, `agent_hub.automerge.owners`), without the holds `not_admin`, `not_eligible` and `protected_path`.
    A row counts only while it is not ended and its person is an active admin of the organization; an admin names and ends one, never a session; at most 100 per organization.
    The migration names the creator of every organization that is not private while that person is an active admin; those rows have no `set_by` and no audit row.
    Never deleted (rule E-66), every update kept in `row_history`.
    `merge_request.origin` gains `owner`: the hub's own order of such a pull request of a core repository without a link to a task, once per head and again only after a refusal whose reason passes, at most three per head, each with the key of its attempt (partial index `merge_request_owner_head` on (`org_id`, `repo`, `number`, `head_sha`) WHERE `origin` = 'owner').
    One that gave way to a person's request (`superseded`) counts as none of the three.
    A request that GitHub gave no answer (`unclear`, `read_failed`) is none of the three.
    `merge_request.owner_exempt` boolean NOT NULL DEFAULT false (hub migration `20261229120000_owner_head_writes`): the request's last assessment lifted such a person's exemption, so the executor asks that person's authority again right before the write and at each look in GitHub's merge queue (ADR-695 addendum of 2026-12-29, `merging.executor._owner_gone`).
    Hub migration `20261229142415_owner_head_write_repairs` sets it on every request still waiting in GitHub's merge queue (`queued` with `enqueued_at`) that was enqueued before the column came, whose exemption no column recorded
    `merge_request.review2_follows` boolean NOT NULL DEFAULT false (hub migration `20261231233800_merge_after_stored`, which sets it on such waiting requests without a clean Review 2 of their head):
    the request's last assessment let Review 2 follow the merge, so the executor asks that fact again right before every send and at each look in GitHub's merge queue (ADR-1153, amendment of 2026-12-30, `merging.executor._follow_gone`)
- Table: `core_head_write`
  - Columns: PK `operation_id`, `org_id`, `task_id`, `repo_id` → `core_repo`, `branch` text (1 to 255 characters, counted so since `20261229142415_owner_head_write_repairs`), `head_sha` text (40 or 64 hex), `before_sha` text NULL (40 or 64 hex), `created` boolean (only with `before_sha` NULL), `boundaries` text[] NULL (at most 4), `at` timestamptz, `base_sha` text NULL (40 or 64 hex)
  - Indexes: (`repo_id`, `branch`, `at`) INCLUDE (`task_id`), (`repo_id`, `head_sha`) INCLUDE (`task_id`, `boundaries`, `base_sha`), and since hub migration `20270102015000_core_head_write_newest`, built concurrently, (`repo_id`, `branch`, `operation_id`) and (`repo_id`, `branch`, `task_id`, `operation_id`)
  - Notes: the head a succeeded `github.push`, `github.rebase` or `github.create_branch` of a session published in a listed core repository (ADR-695 addendum of 2026-12-29, hub migration `20261229120000_owner_head_writes`, `agent_hub.automerge.heads`): what its `succeeded` transition named (`written`).
    Since hub migration `20261231040500_base_take` also a merge of the base the hub itself made in a merge owner's pull request and proved to be its own (`agent_hub.automerge.takenin`): `operation_id` is then the ID of the row of `base_take`, `task_id` the task of the head before, and that head the one boundary.
    `before_sha` and `created` are kept for the record and prove nothing; `boundaries` are a push's boundary commits (03-api.md, `written`), null when the device named none, so the row proves nothing.
    `base_sha` (hub migration `20261229160000_core_default_head`) is the head of the default branch the push's walk passed over (03-api.md, `written`); a row counts as proof only while a kept answer of GitHub names it contained in the default branch since the last sign of a step back (`core_default_answer`, hub migration `20261230100000_core_default_ancestry`), and a row without it proves nothing.
    The function `core_head_chain(repo, branch, head)` answers the task of the newest such row with boundaries of the head and, recursively, of each boundary (one row per head, the newest by `at` whose `base_sha` has a row of `core_default_answer` with `contained_at` later than `core_default_since(repo)`; it reads every row of each head it probes, as many as the head was written).
    The function `core_default_since(repo)` answers infinity (nothing counts) while the repository has no kept read or `ancestry_github_id` is not its `github_id` or `ancestry_branch` not its `default_branch`.
    It answers infinity as well while the newest kept read began less than a minute after `ancestry_doubt_at` (a sign suspends the answers), or while a push gap of `gh_delivery_gap` is listed since a minute before `ancestry_read_at` (by `listed_at`, the hub's time).
    The gaps counted are those of the repository's GitHub ID or of none, whatever their reason (since hub migration `20261230180000_core_default_gap_any_reason`, before without the reason `owner`); a gap of another ID counts for none.
    Otherwise it answers `ancestry_void_at` (the newest read that broke the chain), minus infinity without one.
    It answers null when the proof breaks (a head or boundary no such row names, a head that rests on itself or on a head its proof already rests on, more than 200 heads with a head reached on two ways counted twice); the branch plays no part.
    A merge owner's exemption (`owners.HEAD_OWN`) holds only while every such task is a task of that person and no row of a task of anybody else names the branch since two days before the pull request was opened: every commit the branch carries besides the default branch is then the work of that person's tasks.
    A row is never changed or deleted.
    `repo_id` and `branch` are plain text as in the involvement rows of a core repository (ADR-1137 section 6)
- Table: `core_default_answer`
  - Columns: PK (`repo_id` → `core_repo` ON DELETE CASCADE, `base` text (40 or 64 hex)), `org_id`, `wanted_at` timestamptz, `number` integer NULL (positive), `cycle` integer (default 0, not negative), `asked_at` timestamptz NULL, `contained_at` timestamptz NULL (at most `asked_at`), `due_at` timestamptz NULL, `named_at` timestamptz NULL (hub migration `20261230180001_core_default_one_window`)
  - Indexes: (`repo_id`, `number` NULLS FIRST, `due_at` NULLS FIRST, `base`) INCLUDE (`contained_at`) (`core_default_answer_due`), (`repo_id`, COALESCE(`due_at`, `named_at`) NULLS FIRST, `base`) INCLUDE (`contained_at`, `due_at`, `cycle`, `number`) (`core_default_answer_waited`)
  - Notes: GitHub's answer per head of the default branch a proof rests on (ADR-695 addendum of 2026-12-30, hub migration `20261230100000_core_default_ancestry`, `agent_hub.automerge.heads`).
    `wanted_at` is the hub's time a push of a merge owner's task (`heads.pushed`) or the walk of the open pull requests (`heads.wanted`) last named the base, `number` the number of the lowest open pull request whose walk named it (null for a push alone), `cycle` the walk's round over the open pull requests that named it last.
    `asked_at` is the start of the newest confirming read that asked it, `contained_at` the start of the newest confirming read whose answer named it contained (null after an answer outside; an answer GitHub could not give leaves it), `due_at` when it may be asked again (an answer of none or outside doubles the wait, at most `heads.BACKOFF_MAX_S`).
    A row counts in `core_head_chain` only while `contained_at` is later than `core_default_since(repo)`; a valid answer is never asked again.
    At most `heads.ANSWERS_MAX` = 4000 rows per repository stay after every trim: every read and every push that names a base remove all beyond the ones that rank first (a walk of the last two rounds, then the lowest `number`, a push's last).
    A trim sees no row of a transaction that has not committed, so at a commit there are at most 4000 + `heads.FOUND_MAX` = 1005 (one read) + one per push transaction open beside it; the next trim removes them.
    `named_at` is the hub's time a walk or a push named the base first, never changed after (null for a row the hub of before named).
    A read asks in three turns (`heads.LANES`, three ranges): the base of a push alone (`number` null) that waited longest and the bases of the lowest `number` by `core_default_answer_due`, and the base that waited longest of all, by `due_at` or, never asked, `named_at`, by `core_default_answer_waited` (follow-up of #4526, point R1).
    Not in the backup (`agent_hub.backup.tables.EXCLUDED`): the next reads ask GitHub again.
- Table: `core_default_head`
  - Columns: PK `id` bigint (identity), `org_id`, `repo_id` → `core_repo`, `branch` text (1 to 255 characters), `sha` text NULL (40 or 64 hex), `line` bigint NULL (at most `id`), `at` timestamptz, `read` boolean (default false), `stamp` bigint NULL, `checked` bigint NULL (at most `id`), `clean` boolean (default false)
  - Indexes: (`repo_id`, `id` DESC) INCLUDE (`branch`, `sha`, `line`), (`repo_id`, `sha`) INCLUDE (`line`, `id`)
  - Notes: one row per delivered push to a listed core repository's default branch, and one per read of the hub that counted a head or found a doubt (ADR-695 addendum of 2026-12-29, hub migrations `20261229160000_core_default_head` and `20261229214500_core_default_head_confirmed`).
    Since hub migration `20261230100000_core_default_ancestry` (ADR-695 addendum of 2026-12-30) no statement of the hub reads or writes it any more and no proof counts against its line.
    Only the hub of before still writes rows during the rollout, and a row in doubt (`line` null) it adds sets `core_repo.ancestry_doubt_at` (trigger `core_default_head_doubt`, function `core_default_doubted`); what follows is the record of the line of before.
    `org_id` is the repository's organization, `sha` is null for a deleted branch or a head no read may confirm, `line` is null in doubt, and `at` is the hub's clock, never older than the newest row's.
    `agent_hub.automerge.heads.default_pushed` writes the deliveries from `agent_hub.pulls.handoff`, `heads.confirm_default` the reads from `agent_hub.pulls.reader`.
    One rule: a head counts only when the hub's own read found it, or a later head of a chain of plain pushes from it, on the default branch, with the repository's newest row still the newest under the repository's advisory lock; a delivery alone never makes a head count.
    The read decides at once when it found exactly the head of a waiting newest row of the line, otherwise only when it began at least a minute after the newest row; a read within that minute writes nothing.
    A delivered push keeps the line (`line` of the line's newest row, `read` false: its head waits) only when it is not forced, leaves a head, starts exactly at the head of the line's newest row of the same branch, and GitHub's time of the push (`repository.pushed_at`) is newer than `stamp`, the newest GitHub push time the line knows (a tie is no newer).
    The line's newest row is the newest row itself, or the newest row of a line before `clean` doubts.
    After `clean` doubts such a row keeps no read row (`checked` null), so nothing counts until a read finds its head.
    After a doubt that names a head, a plain push from exactly that head with a newer time, and then from the chain's newest head, writes a chain row: `line` the doubt's `id`, neither `read` nor `clean`, `checked` null, so nothing counts on it.
    A read that found exactly a chain row's head decides once it began a minute after the doubt (not after the newest row) and goes on with the chain's line.
    Every other push adds a row in doubt (`line` null): forced, a deleted branch, one that starts elsewhere, one without a time or with an older one (then `sha` null: known to be out of order), the first one after GitHub's default branch changed; a second hook's copy of the newest push adds no row.
    A read row (`read`, `checked` its own `id`) goes on with the newest row's line when it found that row's head, or with the line of the line's newest row when the newest row is a `clean` doubt and it found that row's head, and begins a line (`line` = its own `id`) when the newest row is another doubt and it found its head.
    A read that found another head adds a row in doubt with it, also while the line holds, and one that names another default branch than the newest row always does.
    A read's `stamp` is GitHub's `repository.pushedAt` of the same answer; `checked` is the line's newest read row at or before the row; `clean` marks a row of a counted line, or a doubt from a plain push delivered out of order that named no head and follows a row of a counted line or a clean doubt.
    The order is the `id`, never a clock; within a line every head is an ancestor of the head of the line's newest row.
    The function `core_default_line(repo)` answers the current line: the line of the repository's newest row while that row names a head and the branch `core_repo` names as default, its `checked` row is a read of that line, and `gh_delivery_gap` names no push of the repository the hub missed since a minute before that read; else null, and no proof counts.
    `core_head_chain` counts a `base_sha` only as a head of that line with an `id` up to the newest row's `checked`, and reads the newest such row of each head of a proof once, with its task.
    Every row from before `20261229214500_core_default_head_confirmed` came from a delivery and has no read row, so its heads count no more; such rows look like a chain, so the first read that begins a minute after the row their line began with and finds the newest row's head continues that line, and its heads count from then on.
    A row is never changed or deleted; `repo_id` and `branch` are plain text as GitHub's push delivery names them.
    The backup carries the rows of the organization with those of `core_head_write`; without them no proof counts
- Table: `step_confirmation`
  - Columns: `id` PK, `user_id`, `agent_id`, `method`, `route`, `target`, `request_sha256` bytea (32 bytes), `fields` jsonb (an object, default empty), `created_at`, `expires_at`, `decided_at` NULL, `outcome` NULL (`confirmed` or `declined`, with `decided_at`), `proven_by` NULL (the confirming passkey), `used_at` NULL,
    `act` jsonb NULL (the act of the person on GitHub the request asks for, ADR-3819) and `envelope` jsonb NULL (the request the person signed for it, only with an `act` that was confirmed);
    partial index of the gate (`user_id`, `agent_id`, `method`, `target`, `request_sha256`) WHERE `used_at` IS NULL, partial index of the open list (`user_id`, `expires_at` DESC, `id` DESC) WHERE `outcome` IS NULL
  - Notes: the person's single-use confirmation of one request of an agent on a step of the person (ADR-1750 gap G1, hub migration `20261219174500_step_confirmation`, `agent_hub.stepconfirm`, feature `step_confirmation`).
    The gate stores a pending row for the agent's refused request and consumes a confirmed one once for the identical request within five minutes; the person confirms with a passkey assertion or declines.
    It holds no body, only its SHA-256 and its decisive fields (`fields`: the top-level booleans, integers, nulls and UUIDs of a JSON object body, at most 16, which the person sees before confirming; no text, so no secret), and for an act on GitHub that act; decided and used, never deleted (rule E-66), every update kept in `row_history`
- Table: `agent_proof`
  - Columns: `id` PK, `agent_id`, `user_id`, `act` text (`[a-z][a-z0-9_]{0,63}`), `target` text (1 to 256 bytes), `content_sha256` bytea (32 bytes), `challenge` bytea (32 bytes, drawn by the hub), `created_at`, `expires_at`, `signed_at` NULL with `signature` text NULL (the agent's), `acted_at` NULL (only when signed), `voided_at` NULL (never with `acted_at`);
    partial index of the open rows (`agent_id`, `act`, `target`) WHERE `acted_at` IS NULL AND `voided_at` IS NULL
  - Notes: the own proof of an agent with full access for an act that a person proves with a passkey (ADR-4880, hub migration `20261231210000_agent_proof`, `agent_hub.agents.proof`).
    A challenge is signed once within five minutes and acted on once within 24 hours; the revocation of the agent voids its open rows in its own transaction, and a new challenge for the same act and target voids the unsigned one before it.
    No gesture of the person and no content, only its SHA-256; never deleted (rule E-66), every update kept in `row_history`
- Table: `orchestrator_claim`
  - Columns: `user_id` PK, `holder_agent` uuid NULL (NULL exactly for the hosted orchestrator), `holder_name` text (`[a-z][a-z0-9-]{0,31}`), `since`, `expires_at`, `way` (`taken`, `handed_over`), `ended_at` NULL
  - Notes: which orchestrator of a user runs the passes (ADR-2807, hub migration `20261226100731_orchestrator_claim_and_leads`, `agent_hub.orchestration`); live while `ended_at` is NULL and `expires_at` is ahead.
    Taken, renewed, handed over and released by one conditional statement each; ended, never deleted (rule E-66), every update kept in `row_history` except a renewal, which changes only `expires_at`
- Table: `orchestrator_lead`
  - Columns: (`user_id`, `target`) PK, either `task_id` or `repo` (lower case) with `number`, `holder_agent` uuid NULL, `holder_name`, `since`, `until`, `way` (`set`, `handed_over`), `ended_at` NULL;
    partial index of the leads not ended (`user_id`, `until`)
  - Notes: which orchestrator of a user leads a task or a pull request, until when (same migration and module); while it lives the hub refuses the writes of the user's other orchestrators on it.
    One row per target, taken again after its end; never deleted (rule E-66), every update kept in `row_history`
- Table: `orchestrator_watch`
  - Columns: (`user_id`, `task_id`) PK, `since`, `ended_at` NULL, `event` (`idle`, `question`, `failed`, `stopped`) and `event_at`, both NULL without an open event;
    partial indexes of the watched ones (`user_id`, `since`), of a task's watchers (`task_id`, `user_id`) and of the open events (`user_id`, `event_at`)
  - Notes: the tasks the passes of a user's orchestrators watch (same migration and module); ended, never deleted (rule E-66), every update kept in `row_history`
    `event` is the newest event of the task no pass has named yet (hub migration `20261226180220_orchestrator_passes`), written with the task's attention record (`agent_hub.orchestration.events`)
- Table: `orchestrator_passes`
  - Columns: `user_id` PK, `paused_at`, `not_before`; the open pass `pass_id`, `cause` (`schedule`, `event`), `ordered_at`, `event_tasks` uuid[], `event_kinds` text[], `led_tasks` uuid[] (all NULL without one);
    the last pass `last_pass`, `last_cause`, `last_at`, `last_session` (all NULL before the first); partial unique indexes of `pass_id` and `last_pass`
  - Notes: when the platform starts the passes of a user's hosted orchestrator (ADR-2807, same migration, `agent_hub.orchestration.passes`); no row means nothing was ordered or paused yet.
    IDs, kinds and times only; never deleted (rule E-66), every update kept in `row_history`
- Table: `wg_merge_constraints`
  - Columns: `wg_id` PK, `org_id`, `scope_seq` bigint (0: no settings event), `event_id` uuid NULL (NULL exactly with `scope_seq` 0), `passed_verdicts`, `verdict_profile`, `checks_green`, `github_approvals`, `separate_duties`, `protected_branches` text[] (at most 100), `published_kind` (`user`), `published_by`, `published_at`, `disputed_at` timestamptz NULL
  - Notes: the merge constraints of a workgroup in the clear, as the `settings.workgroup` event `scope_seq`/`event_id` holds them sealed (ADR-1316 D-7, ADR-1660 amendment of 2026-12-19, hub migration `20261219132049_wg_merge_constraints`, `agent_hub.mergepolicy.constraints`).
    Only the event's author sets the row of an event - the person who wrote it, or whose connected agent did (`agent.user_id`) -; anybody else only confirms it; other constraints for the same event set `disputed_at`, and the hub refuses the workgroup's merges until the next settings event is published.
    A person with `wg:write` publishes them, never a device (KONZEPT E-88): a workgroup no person published has its finished links wait `constraints_unjudged` (WP-29a: no device merges); the hub keeps only those of the newest settings event of the scope it holds (index `event_wg_settings` of `event`, migration `20261219132050_event_wg_settings`) and applies them to its own merges.
    One row per workgroup, overwritten by the next publication, never deleted (rule E-66), every update kept in `row_history`
- Table: `wg_merge_constraints_state`
  - Columns: `wg_id` PK, `state` (`current`, `stale`, `disputed`), `newest_seq` bigint, `newest_ts` timestamptz NULL, `newest_id` uuid NULL, `since` (since when the state holds), `told_seq` bigint NULL (the settings event whose present state the admins were told of), `held_since` timestamptz NULL (since when merges may have been refused for it; NULL only when `current`), `held_id` uuid NULL;
    `newest_seq` is the `scope_seq` of the settings event the clients select: the newest by its signed time and then its ID, signed at most 120 seconds after the hub received it; 0 without one.
    `newest_ts` and `newest_id` are that event's signed time and ID, both NULL without one (migration `20270101120000_merge_constraints_selected_event`);
    `held_id` is the last refused request looked at, which ended at `held_since`: the next page of the refusals to take up again starts strictly behind the pair, or at the time itself while the ID is NULL (migration `20270101124100_merge_constraints_dispute_told`);
    partial indexes (`since`) of the workgroups nobody was told of (`wg_merge_constraints_state_untold`) and of the current ones with refusals to take up again (`wg_merge_constraints_state_held`)
  - Notes: what the published merge constraints mean for the workgroup's merges, stored and never derived when asked (KONZEPT E-101, ADR-1316 amendment of 2026-12-31, hub migration `20261231214800_merge_constraints_state`); no row means `unpublished`.
    Written by the triggers `event_merge_constraints_state` of `event` and `wg_merge_constraints_state` of `wg_merge_constraints` in the transaction of the change, `told_seq` by `agent_hub.notifications.constraints`, `held_since` and `held_id` also by `agent_hub.merging.resume`; never deleted (rule E-66).
    A publication or a dispute that changes the state clears `told_seq` (hub migration `20270101124100_merge_constraints_dispute_told`), so the admins told that an event is stale are told of its dispute as well.
    The trigger of `wg_merge_constraints` holds the state to the kept row on every write of it (hub migration `20270101170500_merge_constraints_kept_follow_selected`): `current` or `disputed` only while the kept row is the one of the selected event, or of no event (`scope_seq` 0) while none is selected.
    A kept row of any other event makes the workgroup `stale` at once, keeps `newest_seq`, `newest_ts` and `newest_id` and clears `told_seq`; `newest_seq` is 0 wherever `newest_id` is NULL.
    The repair of the existing rows waits for running writers: hub migration `20270101170400_merge_constraints_repair_waits` locks `wg_merge_constraints` against writes first, before that migration wherever both are pending
    A run of the migrations takes `wg_merge_constraints` before this table, as a publication does: hub migration `20270101115900_merge_constraints_kept_rows_first` takes that lock before every migration that takes either table, whichever of them are pending
    A publication takes its lock on `wg_merge_constraints` before it reads this table (`agent_hub.mergepolicy.constraints.KEPT_FIRST`), so one that begins beside such a run waits there and holds nothing of this table
- Table: `log_query`
  - Columns: (`operation_id`, `attempt` 1–4) PK, `org_id`, `wg_id`, `task_id`, `session_id`, `owner_id`, `triggered_by` NULL, `device_id`, `logql` (1–2048), `range_start`, `range_end`, `row_limit` (1–1000), `direction` (`backward`/`forward`), `outcome` NULL (`ok`, `params_invalid`, `upstream_error`, `timeout`), `entries` NULL, `started_at`, `finished_at` NULL;
    indexes (`wg_id`, `started_at` DESC, `operation_id` DESC), the same with `attempt` DESC (`log_query_order`, migration `20261230094238_log_query_order`: the whole order of the list), (`owner_id`, `started_at` DESC), (`task_id`, `started_at` DESC), (`started_at`) WHERE unfinished
  - Notes: the hub's record of every attempt of a `loki.query` it ran (ADR-775 §5, hub migration `0106_production_logs`): the query text and metadata, never a line of the result; it counts the bounds (an attempt unfinished after 120 s no longer counts as open); the writer inserts and updates, never deletes
- Table: `github_app`
  - Columns: `identity_id` PK → `credential.id` ON DELETE CASCADE, `app_id` bigint (> 0), `slug` text (`^[a-z0-9][a-z0-9-]{0,33}$`), `set_by`, `set_at`, `installation_id` bigint NULL (> 0), `account_id` bigint NULL (> 0), both or neither (`github_app_installation_pair`),
    `head_read_installation_id` bigint NULL (> 0), `head_read_account_id` bigint NULL (> 0), both or neither (`github_app_head_read_pair`),
    `further_installations` jsonb (an array of at most 4 objects `{installation_id, account_id}`, default `[]`; empty without a chosen installation, `github_app_further_needs_choice`)
  - Notes: the public part of a company GitHub record that holds a GitHub App (ADR-681, hub migration `0080_github_app`): written with the record's `PUT` by an admin of the owning organization, removed by a version without `app` and with the record; never for a personal record or in a private organization; the private key, a JWT or a token never reach the hub.
    `installation_id` and `account_id` are the installation of that App the organization chose and the ID of the GitHub account it is on (ADR-1759 §1, hub migration `20261219114809_github_app_installation`).
    They are set by an admin of the owning organization with `PUT /v1/github-identities/{id}/installation` and cleared by a version of the record that names another App; the hub's provider of the one App acts for the organization only with exactly this installation and account, except the further installations and the head read of ADR-1778 §9 below.
    `further_installations` are further installations of the same App on other GitHub accounts ([ADR-2842](../adr/2842-the-hub-acts-through-further-installations-of-its-app.md), hub migration `20261226102800_github_app_further_installations`).
    They are set with the same route, sorted by installation and emptied like the choice; the provider checks each at GitHub and acts through it for the repositories of its account.
    `head_read_installation_id` and `head_read_account_id` are one more installation of the same App on another GitHub account that the organization authorized for the central builds' head read alone (ADR-1778 §9, hub migration `20261221090532_github_app_head_read_installation`), set with `PUT /v1/github-identities/{id}/head-read-installation` and cleared like the choice; they never change it.
    Since 2026-12-22 the partial index `github_app_installations` (`app_id`, `installation_id`) WHERE `installation_id` IS NOT NULL serves the webhook route's lookup of a delivery's installation (hub migration `20261222181539_github_hook_kind`, ADR-2032 S2).
    The chosen installation is the organization admin's unverified choice, written without a GitHub call; the webhook route reads it as a binding of an `app` hook's deliveries, and until S5 such deliveries are never handed to the pull reader (`github_hook` below).
- Table: `github_hook`
  - Columns: `id` PK, `owner` text (a GitHub login in lower case), `secret` bytea (32 bytes), `created_at`, `created_by`, `retired_at` NULL, `kind` text (`owner` or `app`, default `owner`), `app_id` bigint NULL (> 0; set exactly for `app`, `github_hook_kind_app`); index (`owner`, `created_at` DESC)
  - Notes: a GitHub webhook of a GitHub owner (ADR-798 addendum 1, hub migration `0100_github_webhooks`): the hub makes the secret and answers it once to the platform operator; it never reaches a device; a rotation sets `retired_at` of the older hooks a day ahead, retiring sets it now; no row is deleted (E-66); not exported (a restored hub gets new hooks)
    Since 2026-12-22 (hub migration `20261222181539_github_hook_kind`, ADR-1937 section 4.3, ADR-2032 S2) a hook has a kind: an `owner` hook (every hook before) speaks for its `owner`.
    An `app` hook is the webhook of the GitHub App `app_id` and speaks, while the switch `github_hook_kinds` is on, for an installation of that App that a public organization has bound (`github_app.installation_id`); its `owner` names only the account the App belongs to.
    That binding is unverified (Review 1 of #2092): it shows that GitHub signed the delivery for an installation of this App and that a public organization named it, not that the organization owns or installed it.
    So until package S5 replaces it by GitHub's own installation facts (`gh_installation`), an `app` hook's stored deliveries are fed to the platform devices' sealed feed but never handed to the pull reader, whose rows an organization's members read (`agent_hub.webhooks.relay.APP_HOOK_HANDOFF`); the relay reads the kind with the stored row.
    A rotation ends the older hooks of the same kind and owner, for an `app` hook of the same App; the feed's hooks and the budgets' hooked owners read `owner` hooks only.
- Table: `ops_source` **(new, ADR-4755)**
  - Columns: `id` PK, `kind` text (`hub_env` or `live_tests`), `name` text (lower-case letters, digits and hyphens, at most 63), `origin` text NULL (set exactly for `hub_env`), `token_sha256` bytea UNIQUE (32 bytes), `created_by`, `created_at`, `retired_at` NULL, `log_store` boolean NULL, `interval_seconds` integer NULL; unique index `ops_source_live_name` (`name`) WHERE `retired_at` IS NULL
  - Notes: an operations source a platform operator registered (hub migration `20261231121540_ops_sources`): a hub environment with its public origin, or the live tests of the platform.
    Which sources exist is data only: no migration, setting or file of the repository names one.
    `log_store` (only `hub_env`) false gives the source no row `log_access`, and `interval_seconds` (only `live_tests`, 60 to 86400) says how long a run of the live tests counts; both are NULL in a source registered before `20270101104500_ops_source_registration`, which has that row and whose runs count for 26 hours.
    The report token is answered once and only its SHA-256 is kept; retiring sets `retired_at` once and no row is deleted (E-66).
    Not exported: a restored hub gets its sources from an operator again.
- Table: `ops_report` **(new, ADR-4755)**
  - Columns: (`source_id` → `ops_source`, `kind`) PK, `state` text, `colour` text (`green`, `yellow`, `red`, `grey`), `value` jsonb object, `measured_at`, `received_at`, `stale_at` (all three NULL until the first result), `changed_at`, `passed_tests` jsonb list NULL (only `live_tests`); a colour other than `grey` needs `stale_at`
  - Kinds: `hub`, `postgres`, `tunnel`, `backup` (written by the job `ops.probe`), `host`, `log_access` and `live_tests` (written by `POST /v1/ops/reports`)
  - Notes: the newest result per source and kind, entered grey and `not_reported` with its source (same migration).
    An older measurement never replaces a newer one, and the job turns a row grey (`outdated`) once its `stale_at` has passed; the list answers it so from that moment on, so a missing or old result is never green.
    History triggers `ops_report_history` and `ops_report_history_host`: replaced states, colours and values stay in `row_history`, of a `host` only a change of state, since its next report carries the figures again.
    They are selected by the ID of the source, which no organization's export selects; not exported.
    The single tests of a run that failed stand in `value`, so the history keeps them; those that passed stand in `passed_tests` (`20270101104500_ops_source_registration`), which it does not keep.
- Table: `github_delivery`
  - Columns: `seq` bigint PK (one above the highest, under a transaction lock), `delivery_id` text UNIQUE (the replay guard), `hook_id`, `event`, `action`, `sent_at`, `received_at`, `epoch` NULL, `sealed` NULL (both or neither;
    hub migration `0102_github_delivery_sealed`, which dropped the plaintext columns `repo`, `head_sha`, `number`, `state` of `0100_github_webhooks` and rewrote the table, so its files keep none of their values); indexes (`hook_id`, `seq` DESC), (`received_at`)
  - Notes: the feed row of a stored delivery of an event the readers of today route (`deliveries.EVENTS`), written by the relay `webhooks.relay` after the delivery is stored (ADR-1937 section 4.5), its `received_at` the delivery's own;
    its routed fields (repository, head commit, pull request number, state) only sealed for the platform key of `epoch` (`04-crypto.md` §4.15; none kept before the first epoch is certified), as the devices read them; append-only (E-66);
    the whole delivery is in `github_delivery_raw`; the pull requests of the core repositories the hub keeps in the clear in tables of their own (ADR-1137, rule E-83);
    `event` CHECK `^[a-z][a-z0-9_]{0,63}$` (NOT VALID, hub migration `20261221213000_github_delivery_raw`, ADR-1937 W1);
    read by the platform devices' feed `GET /v1/device/github-events`; not exported (no org's data)
- Table: `github_delivery_raw`
  - Columns: `seq` bigint PK (the hub's order of arrival: one above the highest, under a transaction lock), `delivery_id` text UNIQUE (the replay guard), `hook_id`, `event` (`^[a-z][a-z0-9_]{0,63}$`), `action` NULL, `owner` NULL, `repository` NULL;
    `headers` jsonb (an object), `body` bytea, `size` (= `octet_length(body)`), `digest` bytea (SHA-256 of `body`, 32 bytes), `received_at`; index (`received_at`)
  - Notes: every GitHub delivery the hub accepted, of every event, completely and in the clear for every repository (rule E-94, ADR-1937 section 4.4, hub migration `20261221213000_github_delivery_raw`): GitHub's delivery headers with the signature, the body byte for byte, the owner and repository it names;
    append-only (E-66: the writer may only read and insert, the triggers refuse every change); the body keeps PostgreSQL's default storage (pglz), the figures of other storages are in `measurements/github-webhooks.md`; not exported (another owner's texts and code; who may read a body is step 2 of E-94)
- Table: `github_delivery_relay`
  - Columns: `id` smallint PK (= 1), `seq` bigint (the newest stored delivery handed on), `relayed_at` NULL
  - Notes: the one position of the relay `webhooks.relay` in `github_delivery_raw` (ADR-1937 section 4.5), seeded at 0 by its migration and only moved forward; not exported
- Table: `gh_hook_health` **(new, ADR-2032 S1a)**
  - Columns: `hook` text PK (`<kind>:<key>`: `app:<App ID>`; `owner:<login>/<hook ID>` reserved for an owner's webhook of decision O-3), `kind` (`app`, `owner`, the key's prefix), `created_at`, `updated_at`, `lease_until` NULL, `lease_holder` uuid NULL (the pass holding the lease), `compared_through` NULL, `compared_at` NULL;
    `swept_through` NULL (the newest delivery of the last complete sweep), `walk_cursor` NULL (GitHub's cursor, at most 256 characters), `walk_top_at` NULL, `walk_started_at` NULL, `walk_missing` integer, `walk_floor` NULL, `walk_sweep` boolean, `walk_accepted_at` NULL, `first_floor` NULL (the floor of the hook's first walk, below which nothing is compared);
    `stored_seq` bigint NULL (how far the stored deliveries were read to close gaps), `listed_at` NULL, `error` NULL, `error_at` NULL, `budget_unknown` boolean, `import_reason` NULL (`missing`, `window`), `import_at` NULL, `import_since` NULL, `import_until` NULL, `import_before` NULL, `open_failed`, `open_signature`, `open_unstored`;
    `unlisted_until` NULL (hub migration `20261227103500_github_delivery_lost`: the end of the newest walk after more than three days without a complete one; a delivery sent before it can be missing without a gap);
    `signing` jsonb (hub migration `20261231181500_github_hook_signing`: a list of `{hook, first, last}`, which hook of the hub verified the accepted deliveries GitHub lists and GitHub's times of the first and the last; at most 50, of three days)
  - Notes: one row per webhook whose list of deliveries the job `deliveryledger.compare` compares (hub migration `20261222182000_github_delivery_ledger`, `agent_hub.deliveryledger`): the lease of the pass comparing it, how far its list was compared (`compared_through`, GitHub's time; `compared_at`, the hub's),
    the walk in progress with the newest delivery it saw GitHub list as accepted, the last answered or failed list request, an import a walk asked for with the gaps it still has to close, and the open gaps by reason; replaced by each pass (class `cursor`); not exported (no org's data)
    Amended on 2026-12-23: decision O-3 is yes for the permissions of the App; the hooks `owner:<login>/<hook ID>` need the exception from E-62 and KM-36 for the access to the organization webhook, which stays open until KONZEPT E-62 names it, and are not built before then.
- Table: `gh_delivery_gap` **(new, ADR-2032 S1a)**
  - Columns: `id` bigint identity PK, (`hook`, `delivery_id`) unique, `event` NULL, `action` NULL, `http_status` (GitHub's recorded answer of the route, 0 to 999; 0: no answer), `reason` (`failed`, `signature`, `unstored`, `request`, `owner`, `size`), `delivered_at`, `listed_at`;
    `closed_at` NULL, `closed_by` NULL (`stored`, `settled`, `expired`, `import`); partial indexes of the open gaps by hook and reason and by hook and `listed_at` (`failed`, `unstored`): every read of the job and the route goes by `hook`;
    `repository_id` bigint NULL (GitHub's ID of the repository its list names; NULL for a gap opened before hub migration `20261227103500_github_delivery_lost`), with the partial index `gh_delivery_gap_given_up` of the gaps closed `settled`, `expired` or `import` by hook, repository, event and `delivered_at`;
    since #3069 `gh_delivery_gap_lost` (`repository_id`, `event`, `delivered_at`) of the deliveries never stored but those of another owner, for the reads of a session's operations (`agent_hub.ghmirror.losses`, hub migration `20261227150000_github_mirror_lost_facts`);
    since #3800 `gh_delivery_gap_push` (`repository_id`, `event`, `delivered_at`) of every gap of a `push` or without an event, open or closed, for the proof that a run is a branch's (`agent_hub.workflowruns.origin`), built concurrently, hub migration `20261228221200_github_delivery_gap_push`
  - Notes: one row per delivery GitHub lists that the hub does not hold (hub migration `20261222182000_github_delivery_ledger`): a refusal the route keeps (`request` `400`, `owner` `403`, `size` `413`) is closed `settled` at once;
    `failed`, `signature` and `unstored` (a listed answer `2XX` the hub does not hold) stay open until the delivery is stored (`stored`), a later attempt or the read of its content shows such a refusal (`settled`, with that refusal's `reason`; since #4715), GitHub has it no more or it is older than GitHub's three days (`expired`), or an import replaces it (`import`);
    a refusal `owner` settles nothing where the mirror holds the delivery's repository (`gh_repo`) or GitHub's list names none: such a gap is closed `expired` and counts as lost, a later refusal with the `reason` the gap had while open (#4959, #4976), one first seen as refused with the `reason` `failed` and its `http_status` `403`, closed at once and never open (#5099);
    first seen, a `workflow_job` and a `check_suite` with the action `requested` or `rerequested`, which carry no result, are closed `settled` with `owner` all the same (#5178);
    appended once and `closed_at`/`closed_by` set once, never deleted (E-66, class `kept`): the writer may update only these two, the columns of the redelivery and, since hub migration `20261231101500_github_delivery_gap_reason`, `reason` (column grants); not exported (no org's data)
- Table: `hub_start` [AO]
  - Columns: `id` uuid PK, `kind` CHECK in (`start`,`stop`), `at` timestamptz, `version` text (1 to 64 characters), `commit_sha` text (`unknown` or 40 lower-case hex);
    `clean` boolean NULL (a start only: whether the row before it is a `stop`; NULL for the first row), `oom_kill` bigint NULL (a start only: the container's cgroup v2 `memory.events` `oom_kill`, NULL where it cannot be read); index `hub_start_at` (`at`)
  - Notes: one row per start of the hub process and per orderly stop of a process that recorded its start (`agent_hub.health.restarts`, hub migration `20261222203500_hub_start`), a few a day; the evidence of the hub's restarts and of the kills for memory (`08-monitoring.md` §3.1);
    append-only (E-66: the writer may only read and insert, the triggers refuse every change); not exported (no org's data)
- Table: `hub_wait`
  - Columns: `slot` integer PK (0 to 1999), `minute` timestamptz, `kind` CHECK in (`lock`,`queue`), `subject` text (`advisory:<number>`, `row` or `access_pending`), `holder` text (the route's template, job or worker that held the lock or should work on the queue), `holder_state` text, `place` text (up to 1024 bytes: the code locations of its thread);
    `samples` integer, `waiting` integer, `waited_seconds` real, `held_seconds` real, `seen_at` timestamptz; UNIQUE (`minute`, `kind`, `subject`, `holder`); index `hub_wait_seen` (`seen_at`)
  - Notes: what the hub's own work waited for in the database (`agent_hub.db.lockwatch`, hub migration `20261231143000_hub_wait`, `08-monitoring.md` §3): a lock of which a wait or the holder's transaction took longer than 3 seconds, and the queue of the access decisions while it closed nothing for 30 seconds;
    a ring of 2,000 rows, one per minute, kind, subject and holder: a new row takes the place of the oldest one, nothing is deleted; no statement and no ID of a person, task or session; not exported (no org's data)
- Table: `gh_repo`
  - Columns: (`id` bigint (GitHub's repository ID), `owner`) PK, `owner_id` bigint, `owner_login`, `full_name` (lower case), `private`, `fork`, `archived`, `default_ref` NULL, `deleted`, `fact_digest` bytea (32), `seq` NULL, `as_of`, `written_at`, `source` (`delivery`, `import`, `read`); indexes (`full_name`, `as_of` DESC), (`owner_id`)
    and since ADR-2032 S3b `gh_repo_newest` (`id`, `as_of` DESC, `owner`): the rows of a repository ID newest first (`agent_hub.ghmirror.store.OTHERS`)
  - Notes: the mirror of ADR-2032 (package S3a, hub migration `20261222201947_github_mirror`): a repository as the newest stored delivery names it, written by the job `ghmirror.project` (`agent_hub.ghmirror`) under the order rule of `as_of` (the repository's `updated_at`);
    every mirror row carries `seq` (the delivery that wrote it), `as_of`, `written_at` (the delivery's `received_at`) and `source`, and `fact_digest` (the projected facts without `as_of`: a second hook's copy writes nothing, a different digest at the same `as_of` is a tie with one reason);
    `deleted` is not final here: a newer fact that is no deletion opens a restored repository again, and at the same time a deletion wins;
    the order rule holds within the rows of one owner, whatever hook of that owner brought a fact: a transfer or a rename under another owner's login writes a row of that owner beside the former owner's and marks the older of the two `moved` (the binding below), and a rename under the same login replaces the row;
    a fact whose time lies more than five minutes after its delivery's arrival writes no row of the mirror and gets the reason `future` (`gh_sync_reason`);
    the binding (ADR-2032 S3b, hub migration `20261223224127_github_mirror_owner`; decision O-2 is yes, plan section 10): a delivery is authenticated by its hook's secret alone, so every row of the mirror and every reason is bound to `owner`, the GitHub owner whose hook spoke for the delivery that wrote it (`github_delivery_raw.owner`, checked by the webhook route);
    the tables so bound are `gh_repo`, `gh_pull`, `gh_pull_event`, `gh_label`, `gh_comment`, `gh_a38_review`, S4's `gh_check_run`, `gh_status` and `gh_workflow_run`, and `gh_review` and `gh_review_thread` (#2258), and the owner is part of every key:
    a fact one owner's hook sends about another owner's object lands in a row of its own owner; a repository fact written as new or newer marks every other owner's older row of the same ID, or its own row when another's is as new or newer, with the reason `moved` (not current until a newer fact of its own owner or a read);
    where more than eight other owners hold the ID (`store.MOVED_MAX`), one step does not read them all, and the reason `moved` without an owner marks every row of the ID until a read;
    the readers of an owner's rows are the members of the organization a confirmed row of `gh_owner_map` names (plan section 4.5), and nothing reads them before the packages that serve the mirror;
    class `projection`, rebuilt from `github_delivery_raw` by the projector itself on an operator's request (`agent-hub ghmirror rebuild`, `agent_hub.ghmirror.rebuild`, the only writer that deletes rows of the mirror; not by `rebuild-projections`), not exported
- Table: `gh_pull`
  - Columns: (`id` bigint (GitHub's pull request ID), `owner`) PK, `repository_id`, `number` (UNIQUE with `repository_id` and `owner`), `state` (`open`, `closed`), `merged`, `draft`, `author_id` NULL, `author_login` NULL, `head_ref`, `head_sha`, `head_repository_id` NULL;
    `base_ref`, `base_sha`, `label_ids` bigint[], `labels` text[], `created_at`, `closed_at` NULL, `merged_at` NULL, `merged_by` NULL, `merge_sha` NULL, `auto_merge`;
    `declared_class` NULL (`bugfix`, `feature_off`, `tests`, `class_declaration`), `declared_switches` text[], `text_seq` NULL, `text_digest` bytea (32), `fact_digest`, `seq` NULL, `as_of`, `written_at`, `source`; index (`head_sha`)
  - Notes: a pull request of the mirror (ADR-2032 S3a), from `pull_request` deliveries under the order rule of `as_of` (its `updated_at`); its title and text are no columns: `text_seq` names the delivery that holds them and `text_digest` their SHA-256, and the declared auto-merge class is derived from the text at projection (`agent_hub.automerge.declared`);
    class `projection`, not exported
  - The names of the GitHub quota over time take the login of an account from its newest pull request (`agent_hub.github_budgets.quota.LOGINS`), by the index `gh_pull_author` (`20261227093000_github_quota_names`).
- Table: `gh_pull_event`
  - Columns: `id` uuid PK, `pull_id`, `repository_id`, `number`, `action`, `at`, `actor_id` NULL, `actor_login` NULL, `detail` NULL, `seq` NULL, `written_at`, `source`, `owner` NULL (an event of before ADR-2032 S3b, which no reader reads); UNIQUE index (`pull_id`, `owner`, `action`, `at`, `actor_id`, `detail`) NULLS NOT DISTINCT
  - Notes: one action of a pull request a delivery named (ADR-2032 S3a), the sender as its actor; the same event over a second hook is one row, and so is an identical action of the same actor in the same second (a limit until the import of S3c reads the timeline);
    a rebuild's replay writes it too, a second copy being nothing, so the event of a delivery whose first projection failed is written then; append-only (E-66: the triggers refuse every change); not exported
- Table: `gh_label`
  - Columns: (`id` bigint (GitHub's label ID), `owner`) PK, `repository_id`, `name`, `color` NULL, `deleted`, `fact_digest`, `seq` NULL, `written_at`, `source`; index (`repository_id`)
  - Notes: a label of the mirror (ADR-2032 S3a): inserted when new from a pull request's labels or a `label` `created`, replaced by a `label` `edited` in the order of the deliveries (a label object carries no time), `deleted` final; class `projection`, not exported
- Table: `gh_comment`
  - Columns: (`id` bigint (GitHub's comment ID), `owner`) PK, `repository_id`, `number`, `target` (`issue`, `pull`), `author_id` NULL, `author_login` NULL, `created_at`, `deleted`, `text_seq` NULL, `text_digest`, `fact_digest`, `seq` NULL, `as_of`, `written_at`, `source`; index (`repository_id`, `number`)
  - Notes: an issue comment of the mirror (ADR-2032 S3a), under the order rule of `as_of` (its `updated_at`), `deleted` final; its text is no column (`text_seq`, `text_digest`); class `projection`, not exported
- Table: `gh_a38_review`
  - Columns: (`id` bigint (the comment's ID), `owner`) PK, `repository_id`, `number`, `run` (1, 2), `head_sha` NULL, `outcome` (`no_defect`, `defects`, `invalid`), `defects` NULL, `model` NULL, `blocks_merge` NULL, `author_login` NULL, `at`, `ended`, `seq` NULL, `as_of`, `written_at`, `source`; index (`repository_id`, `number`)
  - Notes: the A38 review record of a comment as the hub's parser reads it (`agent_hub.pulls.a38_reviews`, ADR-2032 S3a), written with its comment; `ended` once the comment is deleted or holds no record; class `projection`, not exported
- Table: `gh_sync_reason`
  - Columns: `id` uuid PK, `kind` (`delivery`, `repository`, `pull`, `label`, `comment`, `check_run`, `status`, `workflow_run`), `object_id` NULL (only for `delivery`), `repository_id` NULL, `cause`, `detail` NULL, `seq`, `opened_at`, `closed_at` NULL, `closed_seq` NULL (both or neither), `head_sha` NULL, `owner` NULL;
    `owner` is the owner of the object's row, NULL for a delivery without one and for a closed reason of before S3b;
    `owner` is NULL as well on the reason `moved` of a repository ID that more owners hold than one step decides, which holds for every owner's row of that ID;
    `cause` (`tie`, `field_missing`, `unreadable`, `failed`, `future`, and since ADR-2032 S3b `owner` - a delivery that names no owner, recorded closed - and `moved`); partial index (`kind`, `object_id`, `owner`) INCLUDE (`cause`, `seq`) WHERE `closed_at` IS NULL;
    the migration of S3b gave each open reason the owner of its delivery and closed one without an owner at its own delivery;
    it gave the closed record of a delivery that names a commit (kind `delivery`) its delivery's owner as well, since that record keeps the commit `unknown` for good, for every owner where the delivery names none
  - Notes: why a fact of the mirror is not current (ADR-2032 S3a, plan section 5.1): a tie, a known event without a field, a body that is no JSON object, a failed projection, a fact refused because its time lies more than five minutes after its delivery's arrival (`future`);
    a reason of an object names its repository and stays open, one per object and cause, until a newer fact of the object closes it;
    a later delivery that fails for the object with the same cause supersedes it (closed, one at that delivery opened): the open reason names the newest failing delivery;
    in a rebuild's replay a delivery that fails again while the open reason names a later delivery, which the replay has not reached, gets a reason of its own beside it, so the object may have two open reasons of one cause until a newer fact closes the earlier one or the later delivery fails again and supersedes it;
    a reason of kind `delivery` (no object readable) names the repository where the payload does and is a recorded event: closed as it is recorded, counted with the delivery's outcome in `gh_count`, and no part of the gauge of open reasons;
    appended, closed once (class `kept`), not exported
    Since S4 (hub migration `20261223164829_github_mirror_checks`) also the kinds `check_run`, `status` (its `object_id` the status ID) and `workflow_run` (its run and attempt as one number, run ID times 1,000 plus the attempt, as the row is keyed; `checks.reason_object`).
    Since S4 also `head_sha` NULL: the commit the reason of a delivery of S4's events names where its payload names one, NULL for every other reason; partial index `gh_sync_reason_head` (`repository_id`, `head_sha`) WHERE `head_sha` IS NOT NULL AND (`closed_at` IS NULL OR `kind` = 'delivery'), the reasons that keep a commit `unknown`.
    Since the hub migration `20261224090005_github_mirror_reason_head_seq` that index is (`repository_id`, `head_sha`, `seq`) with the same predicate, so the replay's lookup of the record of one delivery (`projector.RECORDED`) reads one entry.
    Since S3b also the partial index `gh_sync_reason_id_open` (`id`) INCLUDE (`kind`, `cause`) WHERE `closed_at` IS NULL: the open reasons in the order of their ID, by which the check of the running totals reads them page by page.
    Since #2258 (hub migration `20261223234000_github_mirror_reviews`) also the kinds `pull_review` (its `object_id` the review ID) and `review_thread` (the ID of the thread's first comment); the check of the kinds is replaced NOT VALID, since it only widens and the table is retained.
- Table: `gh_count`
  - Columns: (`day`, `outcome` (`projected`, `skipped`, `failed`, `unreadable`, `tie`, `pull`, `review`), `name`) PK, `count`
  - Notes: the projector's deliveries per UTC day by outcome and event or action, its ties by table, and the comparison's new differences by subject and cause (ADR-2032 S3a; class `additive`), for the hub's textfile; not exported
- Table: `gh_position`
  - Columns: `name` PK (`projector`, `compare_pull`, `compare_review`), `seq` (the projector's position in `github_delivery_raw`), `after_id` NULL (the comparison's position in `core_pull` or `core_review`), `moved_at` NULL;
    `rebuild_requested_at` NULL, `clearing`, `clear_table` NULL, `cleared_through` NULL (both set exactly while clearing), `replay_until` NULL (the projector's rebuild of the mirror, only on the row `projector`)
  - Notes: the positions of the jobs `ghmirror.project` and `ghmirror.compare` (ADR-2032 S3a), seeded by the migration (class `cursor`), and the state of a rebuild: the operator's marker, the clearing of the tables forward by key from the last cleared ID of the table being cleared, the position up to which the projector replays;
    a page of the comparison share-locks the row `projector`; not exported
    Since S4 `clear_table` also names S4's three tables, which a rebuild clears only while the switch `github_mirror_checks_model` is on.
    Since #2258 `clear_table` also names `gh_review` and `gh_review_thread`, which a rebuild clears like S3a's tables, before S4's three tables: those come last, so a step with the switch off ends the clearing once it reaches them, and `checks_cleared` is true only where they were emptied.
    Since S3b also `cleared_attempt` (default 0) and `cleared_owner` (default ''): with `cleared_through` the last key the clearing deleted, the whole primary key of the table, so a batch deletes at most its bound of rows however many owners or attempts hold one ID.
    Since S4 also `checks_since` NULL and `checks_through` NULL on the row `projector`: from which `seq` the projector took S4's events with the switch on without a gap (0: from the first stored delivery) and the last `seq` it took so (`projector.ADVANCE_CHECKS`).
    Since S4 also `checks_cleared` (default true): whether the last rebuild's clearing emptied S4's tables, set false by its start and by its end to whether the switch was on; a replay from position 0 starts the range at 0 only with it.
    Since S4 also `checks_rebuilds` (default 0): the rebuilds the projector started, one more at each start; `ci.head_checks` reads it before and after a commit's rows and answers `unknown` (`rebuilding`) when it changed.
    For `ci.head_checks` the range counts only while `checks_through` is the position, that is while the projector's last step ran with the switch on, so a delivery taken with it off is `not_projected` at once.
    A projector that has taken no step yet (position 0 with `checks_cleared`, `checks_since` NULL) counts as projected for `ci.head_checks`; a rebuild's start sets `checks_cleared` false, so its position 0 counts so only after a clearing with the switch on.
- Table: `gh_compare`
  - Columns: `id` uuid PK (the row of `core_pull` or `core_review`), `subject` (`pull`, `review`), `cause` (`equal`, `repository_unknown`, `not_projected`, `mirror_behind`, `core_behind`, `projection`, `ended`, `tie`), `fields` text[], `since`; partial index (`subject`, `cause`) WHERE `cause` <> 'equal'
  - Notes: the comparison's current result per row of the pull reader (ADR-2032 S3a, section 3.7), `tie` for a difference while the mirror's object has an open reason `tie`; each change of a row's cause to a difference is counted in `gh_count` on the UTC day of the change (class `3c`); not exported
- Table: `gh_total`
  - Columns: (`figure` (`count`, `difference`, `reason`), `label`, `name`) PK, `count`
  - Notes: the running totals the mirror's figures read (ADR-2032 S3a, `agent_hub.ghmirror.totals`, amendment of 2026-12-23): `count` per outcome and name of `gh_count` over every day, `difference` per subject and cause of `gh_compare`, `reason` per kind and cause of the open reasons of `gh_sync_reason`;
    each moved in the same statement as the rows it totals (the projector's and the comparison's `COUNT`, the reasons' `OPEN`, `CLOSE`, `REPAIR`), so the textfile and `GET /v1/platform/github-mirror` read at most `totals.ROWS_MAX` rows whatever the counted tables hold;
    an outcome keeps at most `totals.NAMES_MAX` names of events or actions and adds every further one to `other`; `agent-hub ghmirror totals` counts the rows again in one snapshot, page by page by their keys, and names each drift (class `3c`); not exported
- Table: `gh_check_run` **(new, ADR-2032 S4)**
  - Columns: (`id` bigint (GitHub's check run ID), `owner`) PK, `repository_id`, `head_sha`, `name`, `suite_id` NULL, `app_id` NULL, `app_slug` NULL, `status`, `conclusion` NULL, `fact_digest`, `seq` NULL, `as_of`, `written_at`, `source`; index `gh_check_run_head` (`repository_id`, `head_sha`, `owner`, `id`)
  - Notes: a check run of the mirror (hub migration `20261223164829_github_mirror_checks`), from `check_run` deliveries while the switch `github_mirror_checks_model` is on;
    order rule: the rank of `status` (requested 0, pending and waiting 1, queued 2, in_progress 3, completed 4), then `as_of` (`completed_at`, else `started_at`, else its suite's `updated_at`), then the larger digest with the reason `tie`; a re-run is a new run with a new ID;
    its output texts are no columns; joined to pull requests by `head_sha`; class `projection`, not exported
    `app_id` and `app_slug` are the App the run names, or its suite where the run names no ID (a slug the run names alone is not kept).
    What would read as the hub's own App is kept so only when neither names another ID or slug: else they are the slug of the one that does, with its ID only where the two contradict each other, both NULL where it cannot be read, so the run counts as a check (ADR-3794) that no other run of its name replaces and that replaces none.
    Since S3b (hub migration `20261223224127_github_mirror_owner`) each row is bound to the owner whose hook spoke for its delivery, the owner part of the key and of the index after the commit's columns.
    Since ADR-3794 (hub migration `20261228095911_core_run_check`) the partial index `gh_check_run_app_open` (`app_id`, `as_of`) holds the rows not `completed`.
    Since ADR-4550 (hub migration `20261230184500_hub_ci_report`) the partial index `gh_check_run_ci_open` (`app_id`, `as_of`, `id`) holds those of them named `agent/…` but for `agent/light-checks`.
- Table: `gh_status` **(new, ADR-2032 S4)**
  - Columns: (`id` bigint (GitHub's status ID), `owner`) PK, `repository_id`, `sha`, `context`, `state` (`pending`, `success`, `failure`, `error`), `creator_login` NULL (the account that posted it), `seq` NULL, `as_of` (its `updated_at`), `written_at`, `source`; index `gh_status_sha` (`repository_id`, `sha`, `owner`, `id`)
  - Notes: a commit status (S4), from `status` deliveries, written once: GitHub never changes a status, a new one has a new ID, and the newest of a context is the one with the highest ID; its description and target URL are no columns; writer `SELECT, INSERT, DELETE` (no UPDATE: a status is written once; DELETE only for the projector's rebuild); class `projection`, not exported
    Since S3b (hub migration `20261223224127_github_mirror_owner`) each row is bound to the owner whose hook spoke for its delivery, the owner part of the key and of the index after the commit's columns.
- Table: `gh_workflow_run` **(new, ADR-2032 S4)**
  - Columns: (`id` bigint (GitHub's run ID), `attempt`, `owner`) PK, `repository_id`, `head_sha`, `workflow_file` NULL (the path, no content), `check_suite_id` NULL, `status`, `conclusion` NULL, `linked_numbers` integer[] (the numbers of the pull requests the run names), `created_at` NULL,
    `event` NULL, `head_branch` NULL, `head_repository_id` NULL, `linked_head_sha` NULL, `linked_base_sha` NULL, `workflow_name` NULL (as GitHub shows it), `fact_digest`, `seq` NULL, `as_of` (`updated_at`), `written_at`, `source`;
    indexes `gh_workflow_run_head` (`repository_id`, `head_sha`, `owner`, `id`, `attempt`) and `gh_workflow_run_suite` (`repository_id`, `check_suite_id`, `owner`, `id`, `attempt`; a suite belongs to one commit),
    since hub migration `20261226100903_github_mirror_run_branch` also `gh_workflow_run_newest` (`repository_id`, `owner`, `created_at`, `id`, `attempt`), `gh_workflow_run_branch` (`repository_id`, `owner`, `head_repository_id`, `head_branch`, `created_at`, `id`, `attempt`) and `gh_workflow_run_open` (`repository_id`, `owner`, `as_of`) WHERE `status` is not `completed`;
    a branch is the repository's own only when `head_repository_id` is the repository's ID: another ID is a fork's branch, NULL is unknown
  - Notes: a GitHub Actions run at one attempt (S4), from `workflow_run` deliveries, one row per attempt, so the check suite and workflow file of every attempt stay, whether GitHub keeps the suite across a re-run's attempts or gives each a new one;
    order rule within a row: the rank of `status`, then `as_of`, then the larger digest; a consumer reads each run at its newest attempt, as GitHub's list of a commit's runs shows it; class `projection`, not exported
    Since S3b (hub migration `20261223224127_github_mirror_owner`) each row is bound to the owner whose hook spoke for its delivery, the owner part of the key and of both indexes after the commit's columns.
    Since #2801 (hub migration `20261226095416_github_mirror_run_origin`) a row keeps where the run comes from: its event, branch and head repository, and the head and base commit of the one pull request it names; NULL in a row written before.
    The order rule and `fact_digest` leave these five columns out.
    Since hub migration `20261228095911_core_run_check` a row also keeps the workflow's name, which they leave out as well; NULL in a row written before.
    `agent_hub.ghmirror.runs.pull_runs` reads them for the hub's own writes of workflow runs.
  - A consumer on the hub reads the three tables only through `agent_hub.ghmirror.ci.head_checks(connection, repository_id, owner, head_sha, now, *, enabled)`, which answers the runs, statuses and workflow runs of one commit for one owner newest first and the pull reader's rollup of them (`agent_hub.pulls.derive.counted_results`).
    Since S3b it reads only the rows and reasons of that owner; a reason without an owner (of a delivery that names none) keeps the commit `unknown` for every owner, and another owner's reason never does.
    The check runs of the App that only show a run are left out of that rollup (ADR-3794, `agent_hub.dfx_app.display`).
    In that rollup a newer run supersedes an older one of the same name in the same workflow or where either run's workflow is unknown (empty), the workflow being the file of the run's check suite in `gh_workflow_run`.
    A GitHub Actions run whose workflow run the mirror does not hold makes the state `unknown` (`unsettled`), since its empty workflow could hide a failing run of another workflow.
    The state is `success`, `failure` or `pending` only while current, else `unknown` with its reasons (`switch_off`, `not_projected`, `rebuilding`, `projector_behind`, `not_held`, `unsettled`, `too_many`) and no rows: missing or outdated data never counts as green (E-93).
    Since #2318 also the reason `moved`: the projector's position (`gh_position.seq`) is read before and after a commit's rows (`ci.POSITION`, `ci.AGAIN`), and a change of it visible between the two reads makes the commit `unknown`.
    Under READ COMMITTED each statement reads a snapshot of its own, so a step of the projector committed between the reads is seen by the last read.
    A caller already in a REPEATABLE READ transaction reads one snapshot, so its answer is of one state, without detecting a later commit.
    A failed delivery of S4's events names the commit of its payload (`gh_sync_reason.head_sha`) and makes only that commit `unsettled`: its open reason until a newer fact closes it, its closed record (kind `delivery`) for good where its object ID cannot be read, recorded also by a replay with the switch on when the delivery was taken with it off.
    A rebuild's replay is the first projection of the deliveries of S4's events stored while the switch was off, so for S4's kinds it opens the `tie` and `future` reasons once, as a first projection does, and a fact written as new or newer closes the object's open reasons of its own and earlier deliveries (`store.REPLAY_CLOSE`); S3a's kinds open none in a replay.
    Not covered: a failed delivery whose body is no JSON object or whose payload names no readable commit or repository ID makes no head `unknown`; the first consumer that gates on `head_checks` lists this gap in KONZEPT part D (E-93 point 9).
- Table: `gh_review` **(new, ADR-2032 S3b, #2258)**
  - Columns: (`id` bigint (GitHub's review ID), `owner`) PK, `repository_id`, `number` (the pull request's), `author_id` NULL, `author_login` NULL, `state` (upper case, as GitHub's list of a pull request's reviews names it), `commit_id` NULL, `fact_digest`, `seq` NULL, `as_of` (`submitted_at`), `written_at`, `source`
  - Notes: an ordinary review of a pull request (hub migration `20261223234000_github_mirror_reviews`, `agent_hub.ghmirror.reviews`), from `pull_request_review` deliveries while the switch `github_mirror` is on; the fields the hub's readers of a review read of today, its text no column;
    order rule: the later `as_of`, then the larger digest with the reason `tie`; a dismissal is final, as a deletion is, since GitHub keeps the submission time of a dismissed review, and the state of a `dismissed` delivery is its action; bound to its owner like every row of the mirror; class `projection`, not exported
    A review delivery that fails (`field_missing`, `failed`) may have lost the review's dismissal, so its reason stays open until a dismissal of the review is written, also through later facts of another state and rebuilds; a consumer reads a review as approving only where its row names `APPROVED` and the review has no open reason.
    `edited` boolean (#3069, hub migration `20261227150000_github_mirror_lost_facts`): a delivery `edited` of the review arrived, whatever the order rule said of its fact, so `seq` may name the delivery of an older text; true for the rows written before the column, until a rebuild.
- Table: `gh_review_thread` **(new, ADR-2032 S3b, #2258)**
  - Columns: (`id` bigint (the ID of the thread's first review comment), `owner`) PK, `repository_id`, `number` (the pull request's), `resolution` NULL (`resolved`, `unresolved`, `conflict`), `seq`, `written_at`, `source`
  - Notes: a review thread (`agent_hub.ghmirror.reviewstore`), from `pull_request_review_comment` (a comment's own ID when it answers none, else the comment it answers) and `pull_request_review_thread` deliveries while the switch `github_mirror` is on; its comments' texts, lines and diffs are no columns;
    a thread payload carries no time of its resolution, so each fact is merged into the row in one statement and every order of the deliveries ends in the same row: `resolution` NULL while no thread event named it, the one state all named, `conflict` once two named different states, and `seq` and `written_at` of the latest delivery;
    only `resolved` lets a consumer read the thread as resolved, every other value blocks, and a thread's reason is closed by no later fact; bound to its owner; class `projection`, not exported
  - A session's reads take the reviews and the time of the newest delivery from the two tables (`agent_hub.ghmirror.sessionread`, #3054), by the indexes `gh_review_pull` and `gh_review_thread_pull` on (`repository_id`, `number`, `owner`) (hub migration `20261226201500_github_mirror_review_number`).
    A pull request's reviews or threads from before the hook arrive only with the import of S3c, and the delivery of `pull_request_review_thread` needs the hook's subscription to it, which `agent_hub.webhooks.deliveries.EVENTS` does not name.
- Table: `gh_owner_map`
  - Columns: `id` uuid PK, `owner` (a GitHub login, lower case), `org_id`, `requested_by`, `requested_at`, `confirmed_by` NULL, `confirmed_at` NULL (both or neither), `ended_by` NULL, `ended_at` NULL (both or neither); partial UNIQUE index (`owner`) WHERE `ended_at` IS NULL, index (`org_id`, `requested_at` DESC)
  - Notes: the mapping of a GitHub owner to a platform organization (ADR-2032 S3b, plan section 4.5, hub migration `20261223224127_github_mirror_owner`, `agent_hub.ghmirror.owners`): an active admin of the organization asks for it, a platform operator confirms it, either ends it; one open request or mapping per owner;
    only a confirmed mapping will name the readers of the owner's rows of the mirror, and nothing reads it yet; history by `hub.keep_row()` (org), exported with the organization
- Table: `github_delivery_count`
  - Columns: (`day`, `outcome` CHECK in (`received`,`refused`,`handoff_failed`,`handoff_skipped`), `reason`) PK, `count`
  - Notes: deliveries per UTC day: received by event (every event, `reason` CHECK `^[a-z][a-z0-9_]{0,63}$` NOT VALID since `20261221213000_github_delivery_raw`), refused by reason, stored ones whose hand-off to the pull reader failed by event (`handoff_failed`, hub migration `20261214184152_handoff_failed_count`, ADR-1137 section 3), for the hub's textfile; not exported
    Since 2026-12-22 (hub migration `20261222181539_github_hook_kind`, ADR-2032 S2): the refusal reason `installation` (an `app` hook's delivery without a bound installation) and the outcome `handoff_skipped` with the reason `app_hook`, a relayed delivery of an `app` hook the relay did not hand to the pull reader on purpose (`agent_hub.webhooks.relay.APP_HOOK_HANDOFF`, until S5).
    Since 2026-12-27 (intern#800): the refusal reason `owner_unread` (`400`), a delivery whose owner cannot be read; before, it was counted `owner`.
- Table: `github_hook_delivered`
  - Columns: `hook_id` PK (a `github_hook`), `deliveries` bigint (> 0), `last_received_at`
  - Notes: since 2026-12-22 (hub migration `20261222203238_github_hook_delivered`, the repair of V-PR2114 of `hub-call-inventory.md`) each hook's rows in `github_delivery` and the newest `received_at` of them, moved by the feed's write in the same statement (`agent_hub.webhooks.store.RECORD`) and read by key by the operator's list (`GET /v1/platform/github-hooks`), which counted the feed before;
    the migration filled it from the feed in steps of 25,000 `seq`; an update only adds a delivery and raises the time, no row is deleted (E-66); not exported
- Table: `github_budget_word`
  - Columns: (`identity`, `resource`, `device_id` → `device.id`) PK, `rate_limit`, `remaining`, `reset_at`, `seen_at`, `received_at`
  - Notes: a central executor's newest word on a GitHub budget (ADR-1051, hub migration `20261212160512_github_budgets`; `POST /v1/device/github-budgets`): GitHub's limit, remaining and reset as of its last answer to the executor;
    replaced by its next report as GitHub's word moves (a later window replaces it, within a window the limit and remaining of the word with the most used stay together -
    the lower remaining while the limit stays -, an earlier window changes no figure: the CI controller and its runner's daemon report under one device; `store.WORD_UPSERT`) (class `cursor`); `reset` and `seen` at most 2100-01-01 (`routes.TIMESTAMP_MAX`);
    `identity` is `account:<id>`, `installation:<id>`, `app:<id>` or `key:` and a digest; not exported (no org's data)
- Table: `github_budget_count`
  - Columns: (`identity`, `resource`, `minute`) PK, `rate_limit`, `remaining_min`, `counted_*`, `held_*`, `longest_*` (per lane `write`, `read`, `background`), `share_min` double precision NULL (0 to 1), `limit_live` boolean NULL; index (`minute`)
  - Notes: the executors' reports added up per minute: counted requests and holds add up, the longest hold and the limit and remaining of the word with the most used win (the lowest remaining while the limit stays; class `additive`); the rates and holds of the hub's view and textfile; not exported.
    `share_min` is the lowest share of the limit left of the words whose window had not ended when they came, `limit_live` whether there was one; an idle executor's word of an ended window names no share.
    `limit_live` is NULL in a row from before hub migration `20261227150750_github_quota_shares`, also after a later word reached it: the row then keeps its own limit and remaining, and the later word's share counts beside them
- Table: `github_hub_word`
  - Columns: (`identity`, `resource`) PK, `rate_limit`, `remaining`, `reset_at`, `written_at`
  - Notes: the newest word of GitHub to the hub's own clients (`hub_meter`, ADR-1914 section 2a, hub migration `20261227150750_github_quota_shares`), only of a window that has not ended, replaced when that window ends or a word shows more used (`store.HUB_WORD_UPSERT`; class `cursor`);
    read for the current figure of `GET /v1/platform/github-quota`, never for the view that steers the executors' requests; not exported (no org's data)
- Table: `github_held_total`
  - Columns: (`resource`, `seconds` CHECK in (60, 3600), `start`) PK, `held` bigint
  - Notes: the requests held back for a GitHub quota of all identities together, per UTC hour (3600) and, of the executors' alone, per minute (60) (class `additive`; ADR-1914, hub migration `20261227150750_github_quota_shares`, back-filled from the hours and the last day's minutes).
    So `GET /v1/platform/github-quota` adds kept totals whose number the window bounds and not the identities.
    The trigger `github_budget_hour_kept` adds what a statement changes in the holds of `github_budget_hour`, the fold adds those of a report to the minute of its receipt in the same transaction (`store.HELD_UPSERT`); not exported
- Table: `github_quota_identity`
  - Columns: (`resource`, `identity`) PK, `last_hour`
  - Notes: each identity's newest hour with a live word or a held request, moved forward by the trigger `github_budget_hour_kept` alone (the writer only reads it; class `cursor`, same migration): the job `github_budgets.quota` goes through it in chunks to find the identities each period shows, no request reads it; not exported
- Table: `github_quota_row`
  - Columns: (`resource`, `identity`) PK, `app`, `account` NULL, `rate_limit`, `remaining` integer NULL, `free_percent` double precision NULL, `reset_at` NULL
  - Notes: each identity's current figure and name, computed from the kept words by the job `github_budgets.quota` every ten seconds and written where it changed (`quota.keep_scarcest`; class `3c`; ADR-1914, hub migration `20261228173500_github_quota_rows`); the four figures are NULL without a live window; not exported.
    A request reads the rows of its page by the key and computes neither a figure nor an order
- Table: `github_quota_order`
  - Columns: (`resource`, `generation` bigint) PK, `digest` bytea (32 bytes), `kept_at`, `confirmed_at`, `replaced_at` NULL
  - Notes: the generations of the order of the identities, one written by the same job only when an identity joined, left or moved in one of its lists (`digest` is the SHA-256 of all of them; `quota._keep_order`; class `3c`, same migration); `replaced_at` is NULL for the newest; not exported.
    `kept_at` is the first and `confirmed_at` the last pass that found the generation, so a request serves a window its identities were found for (`quota.window`).
    A replaced generation stays for five minutes (`quota.GENERATION_KEPT`) for the reads that began with it, then the job deletes it and its pages, those in statements of at most 500 rows
- Table: `github_quota_page`
  - Columns: (`resource`, `generation`, `range_id`, `sort` CHECK in (`scarcest`, `name`), `page`) PK, `identities` text[]
  - Notes: the identities each period (`range_id`) of the quota chart shows, exactly those with a value or a held request in it, in both orders, 100 per row (`quota.SLICE`; class `3c`, same migration); not exported.
    `scarcest` orders by the share left before its rounding, then by the identity, those without a live window last; `name` by the kind, the account, the App and the identity, compared byte by byte.
    A page of a request is a place in one generation, so it reads two rows at most by the key
- Table: `github_quota_phase`
  - Columns: (`resource`, `state` CHECK in (`current`, `none`, `renewing`, `behind`)) PK, `ends_at` (NULL exactly for `behind`)
  - Notes: what the figures of `github_quota_scarcest` are from the pass on, each state until its end, replaced by every pass (class `3c`, same migration): `current` until the first window they count ends, `renewing` until a pass is overdue (60 seconds), then `behind`; `none` in place of the first two while no identity has a live window; not exported.
    A request selects the state that ends first after its moment and the one after it, and works none out
- Table: `github_quota_scarcest`
  - Columns: `resource` PK, `identity` NULL, `reset_at` NULL, `written_at`, `rate_limit`, `remaining` bigint NULL, `free_percent` double precision NULL, `usable`, `live` integer NULL
  - Notes: the identity with the smallest current share of the quota left and the reset of its window, computed from the kept words by the job `github_budgets.quota` every ten seconds (`quota.keep_scarcest`; class `3c`, same migration); both NULL while no identity has a live word; not exported.
    Beside them stand the figures of all identities with a live word (hub migration `20261228161000_github_quota_free`), all five NULL while none has one, or in a row from before that migration.
    `free_percent` is the product of their free shares in percent, each before its rounding; `rate_limit` and `remaining` are the plain sums of their limits and of what is left, for information and not its source; `usable` of `live` are usable.
    How long they are the current ones is in `github_quota_phase`
- Table: `github_budget_hour`
  - Columns: (`identity`, `resource`, `hour`) PK, `rate_limit`, `remaining_min`, `counted_*`, `held_*` bigint, `longest_*` (per lane `write`, `read`, `background`), `limit_live` boolean, `share_min`, `hub_share_min` double precision NULL (0 to 1); index (`hour`)
  - Notes: the executors' reports and the passes of the hub's own meter (`hub_meter`, ADR-1914 section 2a) added up per hour as `github_budget_count` per minute (class `additive`; ADR-1914, hub migration `20261221151506_github_capacity`, starts empty); the capacity view `GET /v1/platform/github-capacity`; not exported.
    `rate_limit` and `remaining_min` are those of the one word that named the hour's highest consumption (limit minus remaining), taken only while its window touches the hour, and a limit an older word set (`limit_live` false) is replaced by the first live one.
    `share_min` is the lowest share of the limit left that any such word named (hub migration `20261227150750_github_quota_shares`), so an hour that used its quota up says so also when GitHub raised the limit in it; NULL in a row from before that migration.
    `hub_share_min` (same migration) is that of the words of the hub's own clients alone whose window had not ended when they came; NULL without one.
- Table: `github_call_hour`
  - Columns: (`identity`, `resource`, `hour`, `kind`, `endpoint`, `outcome` CHECK in (`counted`,`not_modified`,`cached`,`fresh`,`coalesced`,`batched`)) PK, `calls` bigint; index (`hour`)
  - Notes: the executors' and the hub's own requests per hour by type of work (the hub's begin with `hub.`), endpoint (a fixed set without names) and outcome (class `additive`; ADR-1914 addendum, hub migration `20261221151507_github_breakdown`); the breakdown `GET /v1/platform/github-capacity/breakdown`; not exported
- Table: `github_task_hour`
  - Columns: (`identity`, `resource`, `hour`, `task_id`) PK, `calls` bigint; index (`hour`)
  - Notes: the counted requests per hour and task, each reported session mapped to its task by the hub (class `additive`; same migration); not exported
- Table: `github_budget_report`
  - Columns: `id` bigint identity PK, `device_id` uuid FK `device`, `received_at`, `budgets` jsonb (a list, one entry per budget)
  - Notes: of each central executor's report of `POST /v1/device/github-budgets` only the budgets the fold needs (`store._needed`), each with the device's merged word and its own counts, holds and breakdown (`store._merged_word`), held for the job `github_budgets.fold` (class `owner-exception`; ADR-1914 section 2b, hub migration `20261221151506_github_capacity`); not exported.
    A budget whose own word leaves a lower share than the merged one carries that share too, so the hour keeps it also when GitHub lowered the limit.
    The job folds it into `github_budget_hour`, `github_limit_change`, `github_call_hour`, `github_task_hour` and the defect signal and deletes the row in the same transaction: the owner's explicit exception to E-66 of 2026-12-22 for exactly these rows (ADR-1914 gap G6, KONZEPT part D); the writer holds SELECT, INSERT and DELETE on it, and UPDATE only of the identity `id` for the fold's row lock.
    The trigger `github_budget_report_no_update` (`hub.refuse_change()`, enabled always) refuses every UPDATE, also `SET id = DEFAULT`, so a report is inserted, locked and deleted, never changed; a row lock fires no trigger.
    Only a report the fold needs keeps a row (requests counted or held, a breakdown, or a word that moved); a row takes 1.9 KB stored at production's shape and 16.9 KB at the contract's maximum, about 8,640 rows a day per active executor, which kept forever would take 6 to 26 GB a year each (ADR-1914 Consequences); the table holds only the reports of the last seconds.
- Table: `github_limit_change`
  - Columns: (`identity`, `resource`, `at`) PK, `rate_limit`; index (`at`)
  - Notes: every change of the limit GitHub names for an identity and resource (`x-ratelimit-limit`): a live word (its window has not ended) whose limit differs from the newest row appends one (class `kept`; ADR-1914, hub migration `20261221151506_github_capacity`, starts empty); the `limits` of the capacity view, the newest 50 per budget; not exported
- Table: `github_quota_wait`
  - Columns: (`identity` (`any` for a session's operations), `resource`, `lane` CHECK in (`write`,`read`,`background`,`operation`)) PK, `waits` bigint, `longest_s`, `first_at`, `last_at`
  - Notes: every wait for a GitHub quota counted, each a defect (class `additive`; ADR-1914, same migration): the held requests of a budget report per lane, those of the hub's own GitHub clients (`hub_meter`, ADR-1914 section 2a), and each new end of a session's GitHub quota wait (`operation`); the counter `agent_hub_github_quota_waits_total` of the hub's textfile; not exported
- Table: `github_budget_window`
  - Columns: (`identity`, `resource`, `reset_at`) PK, `sessions` uuid[]
  - Notes: the sessions of every executor that spent a read of their own (neither background work nor writes count) in a window of a budget, for the fair share (class `additive`); not exported
- Table: `github_app_word`
  - Columns: (`slug`, `device_id` → `device.id`) PK, `events` text[], `received_at`
  - Notes: an executor's newest word on the webhook events of a GitHub App (`GET /app`, read at its start and hourly; ADR-1051 §5): the hub alarms an App that lacks an event it routes; replaced by the next report (class `cursor`); not exported
- Table: `github_owner_word`
  - Columns: (`owner`, `device_id` → `device.id`) PK, `open_changes` (the open pull requests; the hub schema names no column after pull requests, `tests/platform/hub/test_schema.py`), `received_at`
  - Notes: an executor's newest count of the open pull requests of a GitHub owner with an active hook (the CI controller's; owners without a hook are not kept): the hub alarms a hook silent for 30 minutes while its owner has open pull requests; replaced by the next report (class `cursor`); not exported
- Table: `repo_watch` **(new, ADR-1035)**
  - Columns: `id` PK (made by the client), `org_id`, `wg_id`, `epoch`, `sealed` (the name under `WK`, `04-crypto.md` §4.11c), `added_by`, `added_at`, `removed_by` NULL, `removed_at` NULL (both or neither), `read_at` NULL, `read_error` NULL, `read_by` NULL; index (`org_id`, `added_at`, `id`) WHERE active
  - Notes: a watched repository of an organization (hub migration `20261212121117_repo_overview`): at most 50 active per organization; a removal is a mark (a choice of this design); `read_*` the metadata of the reader's newest report
    The device reader of ADR-1035 sections 2 to 4 is removed (ADR-1137 §9), so nothing writes `read_*`, `repo_snapshot`, `repo_item` or `repo_change` any more; their rows stay (E-66).
- Table: `repo_snapshot` **(new, ADR-1035)**
  - Columns: `id` PK, `org_id`, `watch_id` → `repo_watch`, `at`, `private`, `open_issues`, `ci_develop`, `ci_staging`, `ci_main` NULL (a branch that does not exist; else `success`, `failure`, `pending`, `none`), `superseded_at` NULL; UNIQUE (`watch_id`) WHERE current
  - Notes: the repository's state, a new row only when it changed, the older one marked `superseded_at` (E-66)
- Table: `repo_item` **(new, ADR-1035)**
  - Columns: `id` PK, `org_id`, `watch_id` → `repo_watch`, `tag`, `at`, `state` (`open`, `merged`, `closed`), `class`, `draft`, `release`, `counted`, `ci`, `mergeable`, `review`, `epoch`, `sealed`, `fp`, `links` jsonb (`[[epoch, tag]]` of the pull request's `pr_link` tags), `superseded_at` NULL; UNIQUE (`watch_id`, `tag`) WHERE current, index (`watch_id`) WHERE current and open
  - Notes: one version of a pull request of a watched repository: a new row only when a clear field or `fp` changed, the older one marked `superseded_at` (E-66); the hub counts the current rows
- Table: `repo_change` **(new, ADR-1035)**
  - Columns: `id` PK, `org_id`, `watch_id` → `repo_watch`, `at`, `kind` (`opened`, `merged`, `closed`, `class`, `branch`), `tag` NULL, `item_id` NULL → `repo_item`, `ref` NULL (`develop`, `staging`, `main`; exactly for `branch`), `from_value`, `to_value`; index (`watch_id`, `at`, `id`)
  - Notes: every change of the overview the hub saw when it wrote a version; append-only (E-66); the answer of `?since=`
- Table: `core_repo` **(new, ADR-1137)**
  - Columns: `id` PK, `org_id`, `full_name` NULL (lower case, `owner/name`), `alias` NULL (at least one of both), `github_id` NULL, `private` NULL, `default_branch` NULL, `listed_at`, `unlisted_at` NULL, `read_at` NULL,
    `read_error` NULL (`alias_unmapped` exactly while `full_name` is NULL, `not_installed`, `forbidden`), `open_issues` NULL, `reader` (`ok`, `throttled`, `not_configured`; default `not_configured`),
    `reader_reset_at` NULL (set exactly while `throttled`), `reconcile_seconds` NULL (60 or 300, set exactly while `ok`),
    `one_review_authors` text[] NULL (the logins of `one_review_authors` of the repository's `.github/pr-guard.json` on its default branch, written by the reader; NULL while it has not read them; hub migration `20261214152049_core_repo_one_review`)
    `read_failure` NULL (the App client's code of the reader's newest failed read: `unauthorized`, `forbidden`, `not_found`, `rate_limited`, `unavailable`, `timeout`, `unreachable`, `invalid_answer`, `refused`), `read_failure_status` NULL, `read_failure_words` NULL (GitHub's words, printable, at most 200 bytes),
    `read_failure_at` NULL, `read_failure_remaining` NULL, `read_failure_reset_at` NULL (the budget then); cleared by a successful reconciliation (ADR-1316 P5, hub migration `20261215194512_auto_merge_read_reasons`)
    `coordinated` (default true; false for a repository the hub reads only because the core organization's overview setting names it, which takes no part in A38 coordination and in the summary; ADR-1516 section 2, hub migration `20261217195912_pull_overview`)
    `reconciled_at` NULL (the start time of the newest reconciliation that completed: every page answered and every pull request it queued written; a pass a hold or a failure ended leaves it; a bump column of the history like `read_at`; ADR-1490, hub migration `20261217214854_core_repo_reconciled`)
    `ancestry_read_at`, `ancestry_github_id` (positive), `ancestry_branch` (1 to 255 characters), `ancestry_tip` (40 or 64 hex), `ancestry_doubt_at`, `ancestry_void_at`, `ancestry_cursor` (positive), `ancestry_cycle` (positive), all NULL
    (the hub's newest kept read of the default branch's ancestry, the newest sign of a step back and the newest break, bump columns of the history;
    ADR-695 addendum of 2026-12-30, hub migration `20261230100000_core_default_ancestry`, `agent_hub.automerge.heads`):
    the hub's time before the read asked, GitHub's ID, the default branch and its tip of the newest read that confirmed or broke the chain (`heads.answered`, an older read never replaces a newer one; the answers per base are rows of `core_default_answer`);
    `ancestry_tip` is NULL after a break whose read GitHub failed on the default branch or its tip (`graphql.Page.default_read`, `graphql.Chain.default_read` false), or whose read found no tip that parses without an error of GitHub, when that break becomes the newest kept read:
    such a read keeps the GitHub ID and the name it gave (else the kept one) and no tip, so no later read that asked a tip confirms that chain, and the next read starts it again;
    a break that began before a newer kept read but commits after it keeps the newer kept read and its tip, and moves the void, the sign (`ancestry_doubt_at`) and the walk's cursor and round (`heads._KEEP`);
    `ancestry_doubt_at` the hub's time of the newest sign, which suspends the answers: a push to the default branch that was not a plain forward push, a push of another GitHub ID (`heads.doubted`),
    a row in doubt of the hub of before (trigger `core_default_head_doubt`), a read that broke the chain, the reader's pass once the newest kept read is older than `heads.MAX_AGE_S` (`heads.expire`);
    `ancestry_void_at` the newest break (a read that found the tip it asked outside the tip it found, another default branch or GitHub ID than the hub kept, or no default branch), at the latest of three times:
    the hub's time it kept that read, the read's own start and the start of the newest kept read before it (`heads._KEEP`, by the reader's clock): no answer kept before counts any more, also where a reader's clock runs ahead of the hub's;
    `ancestry_cursor` the number of the last open pull request the walk of the newest read took (`heads.wanted`, the next one goes on after it), `ancestry_cycle` the walk's round
    `blocked` (default false; a listed `develop` or `staging` is red by the hub's verdict, or by its CI while there is no verdict; ADR-4679, hub migration `20270101073000_core_branch_stored_figures`),
    written by the job `pulls.red_branches` at the end of each pass, and only when it changes
  - Keys: UNIQUE (`org_id`, `full_name`) WHERE listed and named (`core_repo_listed_name`), UNIQUE (`org_id`, `alias`) WHERE listed and aliased (`core_repo_listed_alias`), index (`org_id`, `listed_at`, `id`)
  - Notes: a core repository of `docs/a38.md` for the organization of `AGENT_HUB_CORE_REPOS_ORG` (hub migration `20261214110324_core_pulls`), written by the job `pulls.sync_repos` from `agent_hub/pulls/core_repos.json`.
    An entry of that file with `when: reached` is listed only while `installation_reach.repos` of that organization names it (ADR-2869).
    GitHub's facts, `read_at`, `read_error` (`not_installed`, `forbidden`) and the reader's state are written by the pull reader, the job `pulls.read` (`agent_hub.pulls.reader`), the state on every pass and only when it changed.
    A repository removed from the list gets `unlisted_at` and keeps its rows (E-66); every overwrite is kept by `hub.keep_row()` (bump column `read_at`).
- Table: `core_branch` **(new, ADR-1137)**
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `name`, `listed_at`, `unlisted_at` NULL, `head_sha` NULL, `ci` (`success`, `failure`, `pending`, `none`), `ci_counts` jsonb (counts per conclusion), `read_at` NULL, `pushed_sha` NULL, `linear_since` NULL, `lists_sha` NULL (ADR-2852),
    `light_state` NULL (`green`, `red`) and `light_since` NULL (both or neither, ADR-4679), `delivered_pushes` (0 or more, default 0)
  - Keys: UNIQUE (`repo_id`, `name`)
  - Notes: a listed branch of a core repository; a branch removed from the repository's row gets `unlisted_at` (E-66); every overwrite is kept by `hub.keep_row()` (bump column `read_at`).
    Its head and CI are written by the reconciliation of the job `pulls.read`; a branch GitHub does not have keeps its last head.
    `pushed_sha` is the commit the newest delivered push left, and `linear_since` since when each delivered push followed the one before it without force (hub migration `20261226095417_core_branch_linear`, written by `agent_hub.pulls.handoff`); a forced push or a gap starts it anew.
    `delivered_pushes` counts every push the hand-off took for the listed branch, also one that left `pushed_sha` and `head_sha` as they were (hub migration `20270101074000_core_branch_delivered_pushes`); that a read of the branches which began before such a push writes no older head follows from `core_base_move`.
    `lists_sha` is the head that reconciliation read together with the `seen_sha` of `core_list`; a push moves `head_sha` alone.
    `light_state` is the last verdict of the job `pulls.red_branches` and stays while the checks of a newer head run; NULL until there is one.
- Table: `core_branch_place` **(new, HOT-33 addendum of 2026-12-31)**
  - Columns: `repo_id` → `core_repo`, `name` text (1 to 255 characters, since `20270102001800_core_branch_place_characters`), `org_id`,
    `present` boolean NULL (false after a deletion, NULL while it is not known, since `20270101150500_core_branch_place_unknown`), `at` (the hub's time of the delivery), `pushed_at` NULL (GitHub's time of the push), and since `20270102005500_core_branch_place_bounds` `pushed_from`, `pushed_until`, `deleted_from`, `deleted_until` and `judged_at`, all NULL; writer grants SELECT, INSERT, UPDATE
  - Keys: PK (`repo_id`, `name`)
  - Notes: whether a branch of a listed core repository is there, one row per branch pushed or deleted since hub migration `20270101060000_core_branch_place`, written with a delivered push (`agent_hub.pulls.handoff.signs`), also when the rest of its hand-off fails and while the repository is not listed.
    `pushed_from` and `deleted_from` are the newest time GitHub named for a push and for a deletion, `pushed_until` and `deleted_until` the latest time one can have happened, without GitHub's time when the hub received it.
    Every delivery only raises them, so their order changes nothing.
    `present` is true while `pushed_from` is later than `deleted_until` or there is no deletion, false the other way round, and NULL while neither is proven.
    `at` and `pushed_at` stay for a hub of before, which writes no bounds: where `judged_at` is not `at`, they are taken from its row again.
    `GET /v1/device/core-writer/{owner}/{name}` reads it: a write of a task (`core_head_write`) counts until the latest possible deletion, by the time its operation began, and after a later lost push (`gh_delivery_gap`) neither the row nor a write from before it counts.
    Never deleted; a change of `present` is kept in `row_history` (trigger `core_branch_place_history`, E-66), a time alone is not.
- Table: `core_branch_head` **(new, ADR-4679)**
  - Columns: `branch_id` → `core_branch`, `org_id`, `head_sha`, `before_sha` NULL (the head a plain push named before it; NULL where the hub does not know it), `seen_at`,
    `kinds` text[] NULL (the kinds of cause its last verdict named, empty for a green head, NULL until there is one), `green_at` NULL (when it was green first),
    `unsure` text[] (the kinds that verdict left open: no proof that the head was free of them; `rows` is in both where it named rows of a list the hub could not read there),
    `green_kinds` text[] NULL (the kinds its green verdicts proved the head free of; NULL where none was green or the release before wrote it; hub migration `20270101043000_core_branch_green_kinds`)
  - Keys: PK (`branch_id`, `head_sha`)
  - Notes: a head the hub saw on a listed branch (hub migration `20261231070500_core_branch_red`), written by a delivered push (`agent_hub.pulls.redbranch.heads`) and by the judge.
    The hub deletes no row (E-66); every overwrite is kept by `hub.keep_row()`, as in the three tables below.
- Table: `core_branch_red` **(new, ADR-4679)**
  - Columns: `id` PK, `org_id`, `branch_id` → `core_branch`, `since`, `head_sha` (the newest judged head), `checks` text[] (the names of its red checks, at most 200), `ended_at` NULL, `green_sha` NULL (the head that ended it),
    `checks_total` (the number of `checks`, kept by the trigger `core_branch_red_checks_total`; hub migration `20270101073000_core_branch_stored_figures`)
  - Keys: PK (`id`); UNIQUE (`branch_id`) WHERE `ended_at` IS NULL (`core_branch_red_open`)
  - Notes: one red phase of a branch, open while `ended_at` is NULL; written by the job `pulls.red_branches` alone, and only when something changed.
    An end without `green_sha` says that the hub no longer follows the branch.
    `agent_hub.pulls.redbranch.store.episodes` reads the open ones of an organization with their causes.
- Table: `core_branch_red_cause` **(new, ADR-4679)**
  - Columns: `id` PK, `org_id`, `red_id` → `core_branch_red`, `kind` (`code`, `rows`, `infrastructure`, `unclear`), `reason`, `since`, `ended_at` NULL,
    `entries` jsonb (at most 200 rows of the lists by `list` and `entry`; `late` marks one that did not come with the cause), `entries_total`,
    `first_red_sha` NULL (the first commit the hub saw it on; NULL when no commit brought it), `last_good_sha` NULL (the last commit without it), `unjudged`, `pulls` integer[] NULL (at most 200), `pulls_unnamed`,
    `checks` text[] (the red checks that named it and have not passed since, at most 200), `before_lists` (default false: they named it on a head without the statuses of the lists, `lists_after_checks` below),
    `late_checks` text[] (default empty: the checks of a list that failed beside a cause `rows` and did not come with it),
    `pulls_total` NULL (the number of `pulls`, NULL with it, kept by the trigger `core_branch_red_cause_pulls_total`; hub migration `20270101073000_core_branch_stored_figures`)
  - Keys: PK (`id`); UNIQUE (`red_id`, `kind`) WHERE `ended_at` IS NULL (`core_branch_red_cause_open`); index (`red_id`) (`core_branch_red_cause_phase`, for every cause a phase had)
  - Notes: one cause of a red phase with its own begin and end; several may be open at once.
    It ends only where a head proves it over (ADR-4679, point 8); another defect of the same kind is then a new row with an origin of its own.
    A new head from which the way back does not reach `first_red_sha`, as after a forced push, has the origin looked up again.
    `pulls` holds the pull requests merged after `last_good_sha` up to `first_red_sha`; it is NULL where the hub does not know what lies between, and empty where no commit brought the cause and for `infrastructure`.
    `unjudged` counts the heads between the two that say nothing about the cause, each of which may have brought it, `pulls_unnamed` those whose pull request the hub does not know.
- Table: `core_branch_repair` **(new, ADR-4983)**
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `cause_id` → `core_branch_red_cause`, `state` (`waiting`, `rerun`, `measuring`, `ordered`, `paused`, `shared`, `person`, `ended`), `reason`, `attempt` (0 to 3),
    `shares_id` NULL (the repair of another branch it shares, exactly when `shared`), `run_id` → `measuring_run` NULL (exactly when `measuring`), `head_sha` (the head of the branch when it was written), `since`,
    `next_at` NULL (when the pause ends, exactly when `paused`), `ended_at` NULL (exactly when `ended`),
    `held_since` NULL (when a re-run was first refused for a moment; it stays, so the cause waits for that once)
  - Keys: PK (`id`); UNIQUE (`cause_id`); index (`org_id`, `repo_id`) WHERE `ended_at` IS NULL
  - Notes: the one repair of a cause of a red branch (hub migration `20270101035000_core_branch_repair`), written by the job `redrepair.sweep` alone and only when something changed.
    The hub deletes no row (E-66); every overwrite is kept by `hub.keep_row()`, as in the two tables below.
- Table: `core_branch_repair_order` **(new, ADR-4983)**
  - Columns: `id` PK, `org_id`, `repair_id` → `core_branch_repair`, `kind` (`order`, `ended`), `attempt` (1 to 3), `task_id` → `task`, `ordered_at`,
    `delivered_at`, `delivered_by` (the device) and `session_id` NULL (all three or none), `failed_at` and `failed` NULL (when and why the attempt failed; both or none),
    `task_created` (the hub created the task for this order and closes it when the order reached nobody)
  - Keys: PK (`id`); UNIQUE (`repair_id`, `kind`, `attempt`); UNIQUE (`repair_id`) WHERE `kind` = 'ended'; index (`task_id`) of those neither delivered nor failed
  - Notes: one message of a repair to a task: the order of each attempt, and once that the cause is over.
    `GET /v1/device/notices` hands it out as a notice of the kind `note` (`agent_hub.notices.repair`).
- Table: `core_branch_repair_owner` **(new, ADR-4983)**
  - Columns: `repo_id` PK → `core_repo`, `org_id`, `owner_id` and `wg_id` NULL (both, or none once the setting was taken back), `set_by`, `set_at`
  - Keys: PK (`repo_id`); CHECK `owner_id` = `set_by`
  - Notes: who owns the tasks the hub creates to repair a red branch of the repository, and in which workgroup; an admin names only themself (`PUT /v1/orgs/{org}/repair-owner`).
- Table: `core_branch_notice` **(new, ADR-4979)**
  - Columns: `red_id` → `core_branch_red`, `side` (`red`, `green`), `org_id`, `at`, `ref` NULL (the reference of its rows in `notification`; NULL exactly while `held`), `told` uuid[] (the people it was written for),
    `state` (`held`, `none`, `open`, `sent`, `failed`), `attempts` (0 to 6), `tried_at` NULL, `place` bigint GENERATED ALWAYS AS IDENTITY (the order they were written in, in which those of one branch go out),
    `free_at` NULL (since when it may go: when the one before it on its branch was sent or given up, or when a hub last gave its try back because another one had the turn of the branch; NULL for one that did neither)
  - Keys: PK (`red_id`, `side`); index (`at`) WHERE `state` = `open` (`core_branch_notice_open`)
  - Notes: the notice of one side of a red phase, written by `agent_hub.pulls.redbranch.notices` in the transaction that opens or ends the phase, so its key makes each go out once.
    `held`: the phase has no cause but a cancelled run, so nobody is told yet; `none`: nobody to tell; `open`: written and not sent to the browsers yet; `failed`: not sent after five tries.
    A phase from before the table has no row and is told to nobody.
- Table: `core_branch_rule` **(new, ADR-4679)**
  - Columns: `id` PK, `org_id` NULL (NULL: every organization that lists the repository), `repo` (`owner/name` in lower case), `tests_check` NULL and `times_check` NULL (the commit statuses that judge the two lists), `list_branches` text[],
    `carriers` text[] (the checks that turn red with them), `ignored_checks` text[] (the checks and workflows that judge no branch), `stuck_minutes` (10 to 1440, default 120),
    `lists_after_checks` (default false: the two statuses are posted only after earlier steps of `carriers` passed, so both together prove these steps), `set_at`
  - Keys: UNIQUE NULLS NOT DISTINCT (`repo`, `org_id`) (`core_branch_rule_once`)
  - Notes: what the check names of a repository mean for that judge; an organization's own row goes before the one for every organization, and without a row every failed check counts as itself.
    The migration writes the row of dfxswiss/agent for every organization with a fixed ID; there is no route to change one yet.
- Table: `core_list` **(new, ADR-2784)**
  - Columns: `org_id`, `repo_id` → `core_repo`, `branch` (`develop`, `staging`), `list` (`test-results`, `response-times`), `path`, `seen_sha` NULL (the blob ID GitHub named last; NULL for a branch without the file), `seen_at` NULL (when it was named first; NULL while GitHub never answered this file), `failed_at` NULL (since when GitHub fails on this file; NULL while it answers),
    `blob_sha` NULL and `written_at` NULL (both or neither: the file whose rows `core_list_row` holds, and when they were written), `refused_sha` NULL and `refused` NULL (both or neither: a file the hub did not take over, `unreadable` or `too_large`),
    `asked_at` NULL (when the hub last asked GitHub for the content of lists of the repository, the same on all of its files)
  - Keys: PK (`repo_id`, `branch`, `list`)
  - Notes: one list of a core repository on one branch (hub migration `20261226090000_core_lists`), written by the job `pulls.read` (`agent_hub.pulls.lists`) only when something changed; when GitHub was asked last is `core_repo.read_at`.
    `blob_sha` and `refused_sha` are marks made of the ID and the rules of the hub that read the file (`agent_hub.pulls.lists.mark`); a hub before #4819 kept the ID alone in `blob_sha`.
    Each says something about the file on the branch only while it is this hub's mark of `seen_sha`; a hub that reads by other rules reads the file once more.
    The hub migration `20261231035700_response_times_read_again` cleared the `refused_sha` of every list of response times refused as `unreadable`, so that the job reads it again.
    For a list with a folder of entries one ID stands for the file and the folder in `seen_sha` and in the marks `blob_sha` and `refused_sha`, and for the `production-values.csv` beside it where there is one (ADR-3245).
    The rows are current exactly while `blob_sha` is the mark of `seen_sha` and `failed_at` is NULL, and only of a repository and a branch that are still listed; every overwrite is kept by `hub.keep_row()` (bump column `asked_at`).
- Table: `core_list_row` **(new, ADR-2784)**
  - Columns: `org_id`, `repo_id`, `branch`, `list`, `entry` (the name of the test run or endpoint, at most 1,024 bytes), `state` (`run`, `never`, `unreadable`),
    `at` NULL (set for `run`), `duration` NULL (seconds for a test run, ms for an endpoint), `cores` NULL, `result` NULL (`pass`, `fail`), `ignored_until` NULL, `ignored_unreadable`, `gone_at` NULL (the file no longer has the row),
    `maximum` NULL (the maximum response time in ms the row of an endpoint names; without one the default holds, ADR-4525, hub migration `20261230141308_core_list_maximum`)
  - Keys: PK (`repo_id`, `branch`, `list`, `entry`); (`repo_id`, `branch`, `list`) → `core_list`; partial index (`repo_id`, `branch`, `list`) WHERE `gone_at` IS NULL
  - Notes: one row of such a list as the file has it; whether it is due or red is judged at the time of the question and stored nowhere.
    `20261230141308_core_list_maximum` clears `blob_sha`, `written_at`, `refused_sha` and `refused` of every list of response times, held or refused, so the next read of each file fills `maximum`.
    A row the file no longer has is marked, never deleted (E-66); every overwrite is kept by `hub.keep_row()`.
- Table: `core_skip_read` **(new, ADR-3234)**
  - Columns: `repo_id` PK → `core_repo`, `org_id`, `branch` (the branch read), `started_at` (when the newest read began),
    `head_sha` NULL, `markers` NULL and `read_at` NULL (all or none: the commit whose markers `core_skip` holds, their number, and when they were taken over), `failed_at` NULL and `failure` NULL (both or neither: the newest read failed, and its code)
  - Keys: PK (`repo_id`)
  - Notes: the hub's read of the tests a core repository skips in its code (hub migration `20261227094500_core_skips`), written by the job `pulls.skips` (`agent_hub.pulls.skips`) alone.
    A read runs while `started_at` lies after `read_at` and `failed_at`; every overwrite is kept by `hub.keep_row()` (bump column `started_at`).
- Table: `core_skip` **(new, ADR-3234)**
  - Columns: `org_id`, `repo_id` → `core_skip_read`, `path` (at most 1,024 bytes), `line`, `kind` (`skip`, `todo`, `fixme`, `failing`), `gone_at` NULL (the code no longer has the marker)
  - Keys: PK (`repo_id`, `path`, `line`); partial index (`repo_id`) WHERE `gone_at` IS NULL (`core_skip_listed`)
  - Notes: one marker that always skips a test or a group of tests; never the name of the test or a line of code (E-67).
    A marker that is gone is marked, never deleted (E-66); every overwrite is kept by `hub.keep_row()`.
- Table: `core_pull` **(new, ADR-1137)**
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `number`, `title` (at most 300 characters), `author`, `draft`, `labels` text[], `state` (`open`, `merged`, `closed`), `base`, `head`, `head_sha`, `merged_by` NULL, `created_at`, `updated_at`, `merged_at` NULL, `closed_at` NULL,
    `review_decision` NULL (`APPROVED`, `CHANGES_REQUESTED`, `REVIEW_REQUIRED`; display only), `mergeable` NULL (`clean`, `conflict`), `mergeable_head_sha` NULL, `mergeable_base_sha` NULL, `mergeable_current`, `mergeable_pending_since` NULL, `ci`, `ci_counts` jsonb,
    `review1_count`, `review1_result` NULL, `review1_head_sha` NULL, `review1_on_head`, the same four of `review2`, `comments`, `comment_id` NULL, `comment_author` NULL, `comment_at` NULL,
    `class` (`release`, `superseded`, `draft`, `conflict`, `red`, `merge_ready`, `waiting`), `counted`, `merge_ready`, `release`, `read_at`, `written_by` (`delivery`, `read`, `reconcile`), `delivery_seq` NULL (set exactly for `delivery`), `claimed` (migration `20261214231556_core_pull_claimed`),
    `changed_at` NULL (migration `20261215213012_core_pull_facts`, ADR-1316 P5: the reader's time of the newest change of the row, of a check run or status of its head or of one of its A38 review comments; rows before it took their `read_at`),
    `review2_model` NULL (migration `20261221172108_core_review_model`: the policy's Review 2 model the runs were counted under; another one now makes a reconciliation read the pull request again),
    `responsible_task` uuid NULL (migration `20261222190503_core_pull_responsible_task`, ADR-1137 section 6 amendment of 2026-12-22: the responsible task of the rule, kept by the database),
    `changed_files` NULL and `changed_files_head` NULL (both or neither, migration `20261222223012_core_pull_changed_files`, ADR-1417 addendum of 2026-12-22: GitHub's `changedFiles` of the reader's read of the pull request and the head SHA of that answer; the coordinator reads a head without change only while the count is 0 for exactly the row's `head_sha`),
    `node_id` NULL and `github_id` bigint NULL (above 0, hub migration `20270101234500_merge_release_identity`): GitHub's two immutable IDs of the pull request, as the newest delivery or read that wrote the row names them, so the release of an older pull request of the number never counts for it (ADR-1153);
    a row from before has no `github_id` until its next delivery or read,
    `open_blockers`, `todos_left` and `contained_open_todos` integer default 0, each CHECK >= 0 (migration `20261223134000_pull_records`, [pull request records](../pull-request-records.md)):
    the merge blockers of the review records of runs 1 and 2 at the current head
    (the sum of both records' counts: a finding has no identity across records, so a blocker both runs name counts twice;
    the merge condition `merge_blockers` does not read this column but counts the same sum over the review records at exactly the head it assesses
    (`agent_hub.mergepolicy.engine.HEAD_BLOCKERS`, ADR-2294 point 5) and reads only whether that sum is above 0, unknown while that head has no review record),
    the to-dos the pull request's records opened, and for a release pull request the open to-dos of the tasks it contains;
    each changed in the transaction that changes what it counts (`agent_hub.records.store`; the last by the job `records.contained` that transaction queues in `release_todos_due`, migration `20261224090000_release_todos_due`), 0 for every existing row;
    `open_blockers` is written only for a record at the current head and is not reset when the head moves, since no decision reads it
    (the merge condition counts at the assessed head, as above, and the Agent API serves the merge blockers of the review records at the current head instead, `agent_hub.records.store.pull_extension`),
    `record_agreed` and `record_differed` integer NOT NULL default 0, each CHECK >= 0 (migration `20261223190000_pull_record_agreement`, the review record of [pull request records](../pull-request-records.md)):
    retired (contract change `PULL-RECORDS-NO-COMPARISON`, the owner's hard switch of 2026-12-23): they counted how often a review record and the review comment of the same head and run agreed and differed, and no code writes or reads them any more;
    they keep their values, and no migration drops them, since the hub deletes no stored data without a rule that allows it,
    `decision_hold` jsonb NULL and `merge_hold` jsonb NULL (each an object), `shown_merge_ready` boolean NOT NULL default false and `shown_class` text NOT NULL (migration `20261231145500_core_pull_merge_state`, ADR-1869 section 7)
  - Keys: UNIQUE (`repo_id`, `number`), index `core_pull_open_counts` (`repo_id`, `class`) INCLUDE (`counted`, `merge_ready`, `release`) WHERE `state` = `open`, index (`head_sha`), index (`repo_id`, `number`) WHERE `state` = `open` AND NOT `claimed` (`core_pull_unclaimed`),
    index (`responsible_task`, `repo_id`) WHERE `state` = `open` (`core_pull_open_responsible`, the filter by responsible person, ADR-1516 section 6)
    index (`repo_id`, `number`) WHERE `release` AND `state` = `open` (`core_pull_open_release`, the rows the count of the job `records.contained` writes, migration `20261224090000_release_todos_due`)
    four indexes of the ended pull requests (WHERE `state` <> `open`) for the filters of their list, each with every filtered column and the ID as keys, so a filter with few or no matches reads no row of another one (migration `20261226162500_core_pull_ended_list`):
    `core_pull_ended_list` (`repo_id` DESC, `state`, `number` DESC, `release`, `author`, `class`, `mergeable`, `merge_ready`, `id`), `core_pull_ended_author` with `author` after `repo_id` and also with `claimed` and `title`,
    `core_pull_ended_marked` with `class` after `repo_id`, only those with another class than `waiting`, `release`, `mergeable` = `conflict` or `merge_ready`, and `core_pull_ended_unclaimed` as the first one and with `title`, only those NOT `claimed`
    one index of the open ones for the filters of their list and its count, `core_pull_open_list` (`repo_id` DESC, `class`, `number` DESC, `release`, `author`, `mergeable`, `merge_ready`, `claimed`, `id`, `title`) WHERE `state` = `open` (migration `20261226185500_core_pull_open_list`)
    Hub migration `20261217171330_core_pull_open_counts` built `core_pull_open_counts` in place of `core_pull_open_class` of the same key, so the summary's counts read the index alone.
  - Notes: the current state of one pull request of a core repository, in the clear (ADR-1137 section 8); every overwrite is kept by `hub.keep_row()` (bump columns `read_at`, `written_by`, `delivery_seq`, `claimed`, `changed_at`, `responsible_task`, `decision_hold`, `merge_hold`, `shown_merge_ready`, `shown_class`).
    `decision_hold` is what the hub's merge decision holds an open one with, null while it holds nothing; a page reads what follows from it:
    `merge_hold` (the same while the row is `merge_ready`, else null), `shown_merge_ready` (`merge_ready` and nothing holds it) and `shown_class` (`waiting` for a held one of the class `merge_ready`, else `class`).
    The trigger `core_pull_merge_state` (always enabled, after `core_pull_changed`) keeps the three, and in a coordinated repository sets `decision_hold` to `new_commit` for a new row or head and to `facts_waiting` when `changed_at` moved; it takes no lock.
    Everything else writes the job `evaluation.hold` (`agent_hub.evaluation.hold`), one row per transaction by its key and only while its head and `changed_at` are the ones it read, skipping a row another writer holds.
    `responsible_task` is the task of the rule of ADR-1137 §6 (the rows, else the title match), kept by the database in the transaction of every write of its inputs, with the locks and their order below;
    the writes are (`hub.core_pull_claimed()`) a pull request written or its title changed, a link written, a task closed or opened again, a task created whose prefix a title names, and a repository's `coordinated` changed;
    a link of role `created` takes its task's lock shared, as a working link does;
    the advisory lock of an organization and a task prefix is one of 256 in all (`hub.core_pull_title_lock`: the key of `core_pull_title:<bucket>`, the bucket the hash of the organization and the prefix together modulo 256), so a transaction of many tasks or titles holds at most 256, whatever the number of organizations, and two prefixes of one bucket only wait for each other;
    between the task and the repositories comes that lock: a task's insert takes it exclusive after the audit lock and before it looks for the pull requests of its prefix,
    a writer of a title with a prefix shared before the repository's lock (`agent_hub.pulls.tasks.lock_claims` with the title; the trigger again), so the order is the audit lock, the task, the prefix, the repositories, the rows;
    a backup restore (setting `agent_hub.restoring`, alone on the database) takes no prefix lock, neither for a task nor for a title, as it takes no task lock: one lock per organization and prefix in its one transaction would exhaust `max_locks_per_transaction`;
    the sync of the list takes the repository locks of every repository whose `coordinated` it changes in the order of their keys before its first change (`agent_hub.pulls.sync.write_list`).
    `changed_at` is kept by the database for every writer (`hub.core_pull_changed()` before an insert or update of the row: the written `read_at` when a column but the bump columns changed; `hub.core_pull_changed_by()` after an insert of a `core_check` row of the head or a `core_review` row of the pull request, or an update that changes its state, result or head; none during a restore);
    a later time the writer names itself stays, whatever else its update changes (hub migration `20270101031900_core_pull_own_change`);
    the hub's own commit status `agent/hub` never moves it (hub migration `20261218195431_core_pull_changed_own_status`, ADR-1661 step 5);
    nor does its entry `agent/light-checks` (hub migration `20261226132046_core_head_light`); `ci` and `ci_counts` leave both out (`agent_hub.pulls.derive.HUB_STATUSES`), and the status a heavy check of an earlier CI controller left as well (`agent_hub.pulls.leftovers`, [ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md));
    the check runs with which the hub shows a run (ADR-3794, `agent_hub.dfx_app.display`) have no row in `core_check` at all;
    nor does a change of only `ci`, `ci_counts` and the `class` and `merge_ready` derived from them, which a check moves through its own row (hub migration `20261218204032_core_pull_changed_ci`);
    nor does a change of only the derived `responsible_task` (hub migration `20261222190503_core_pull_responsible_task`, also during its back-fill),
    or of only `decision_hold` and the three columns that follow from it (hub migration `20261231145500_core_pull_merge_state`);
    the facts of auto-merge built before it are stale (`hub.core_pull_facts`).
    `claimed` is true when a `core_pull_task` row makes the rule of ADR-1137 §6 name a task (a `created` or `title` row of a task of the hub, or a row of a working role of a task that is not closed).
    The database keeps it (`hub.core_pull_claimed()`: before the insert of the pull request, after the insert of such a row, after a task is closed or opened again);
    each computes it only after the locks that serialise concurrent writers: the transaction-level advisory lock of the repository (`core_pull_claimed:<repo_id>`) in all three,
    and the transaction-level advisory lock of the task (`core_pull_task_state:<task_id>`), shared by a working row and exclusive only by a close or reopen
    (no lock of the task's row: the hub's other writers of `hub.task` never wait for a working row; a backup restore, alone on the database, takes none: setting `agent_hub.restoring`).
    Lock order for every writer of `hub.task` and of the claims: the global audit lock (`AUDIT_LOCK`), then the task (its row, then its advisory lock), then the repositories' advisory locks (a close or reopen in the order of their keys), then the `core_pull` rows;
    a device's involvement row takes the audit lock before it writes its link (`agent_hub.contexts.involvement.register`), a close or reopen takes it in the trigger before the task's lock, the writers of a pull request or a title link take only the repository's lock and the rows.
    The writers of a repository's heads (the reader's reconciliation and read, the hand-off of a push and of a check) take the transaction-level advisory lock `core_heads:<repo_id>` after the row of `core_repo`,
    and before the repository's claim lock and the rows of `core_branch`, `core_pull` and `core_check` (`agent_hub.pulls.locks`, ADR-3826, third amendment).
    The locks of the commits whose checks they write (`core_check_head:<repo_id>:<head_sha>`) come before the row of `core_repo`.
    So nobody waits for a commit, for the heads, or for a row of `core_repo`, while holding a claim lock that a route needs; the list's sync locks its rows of `core_repo` first for that reason.
    Whoever writes several rows of `core_repo` in one transaction locks them in the order of their IDs.
    Whoever writes several rows of `core_pull` locks them in the order of their repository and number, the trigger functions included (hub migration `20261231205001_core_pull_lock_order`, ADR-3826, fourth amendment).
    `task=none` of the read routes checks only the titles of the open pull requests that are not claimed (`agent_hub.pulls.tasks.none_where`).
    Written by the job `pulls.read` after a full read (`written_by` `reconcile` for a read the reconciliation asked for, else `read`); the merge state and the reviews are read, the CI (`derive.rollup` of the head's checks), the class, `counted`, `merge_ready`, `release` and `on_head` are computed at write time (`agent_hub.pulls.derive`).
    Since #2451 `merge_ready` takes Review 1 and Review 2 of the head for every author (ADR-1153); it does not read the organization's merge setting and decides no merge (`docs/a38.md`, "Which reviews Ready and a merge need").
    Every reconciliation reads an open pull request again whose stored `class` or `merge_ready` its stored facts no longer give, so a row written under an older rule heals also when the reads it queued were lost with a restart or failed.
    Written `delivery` by the webhook route (`agent_hub.pulls.handoff`, ADR-1137 section 3) from a `pull_request` payload whose `updated_at` is not older than the stored one, and when a check or a push of a listed base changes its CI or merge state; `class`, `counted`, `merge_ready`, `release` and the `on_head` flags are computed again with every write (`agent_hub.pulls.derive`).
    Every real class change is a `core_pull_change` row.
- Table: `core_check` **(new, ADR-1137)**
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `head_sha`, `kind` (`check_suite`, `check_run`, `status`), `workflow` ('' without one), `name`, `status`, `conclusion` NULL, `github_id`, `started_at` NULL, `completed_at` NULL, `updated_at` NULL, `heavy`, `read_at`, `counted_at` NULL, `known_at` NULL, `paired_at` NULL
  - Keys: UNIQUE (`repo_id`, `head_sha`, `kind`, `workflow`, `name`)
  - Notes: a check suite, check run or commit status of a head of a pull request or a listed branch; every overwrite is kept by `hub.keep_row()` (bump columns `read_at`, `counted_at`, `known_at`, `paired_at`).
    `heavy` is written no more and a new row has its default, false: no heavy suite runs in the CI (ADR-4554).
    The webhook route writes it from a `check_run`, `check_suite` or `status` payload without a call to GitHub (the newer `updated_at` wins; a run or suite it holds is matched by `github_id`, a new one has `workflow` '' because the payload names no workflow).
    A check run whose App contradicts itself or that names no App's ID, except one that names the slug of the hub's App alone (ADR-3794), has a row of its own: its `workflow` is `app contradicts itself: ` with its GitHub ID, from the webhook route and for GitHub's merge commit from the build, and the CI rollup counts it beside the others of its name.
    Where a later answer proves the App, or takes the proof back, both writers delete the run's row under the other key and store it like a new one, so a run stands in one row; the build touches none written after it began (`DELETE` since migration `20261231023000_core_check_delete`, the row kept by `hub.keep_row()`).
    A run with a row of its own that GitHub's list of the latest runs leaves out keeps it; the build and the reader end it once the mirror holds its end (`agent_hub.pulls.sync.end_apart`), but not where GitHub's answer names it unfinished.
    Where that end is no pass, the row dates from when the mirror got it, so a read that asked GitHub before still counts it; a pass gets no such time, since it would hide an older failure GitHub names.
    Where that end proves the App, the run moves to the row of a proven run; where it proves a display, the row goes.
    A run GitHub names unfinished after an end the hub knows was opened again: `updated_at` then lies one microsecond after that end, or after its start where that is later, so only a later end counts (`agent_hub.pulls.sync.TICK`).
    Of the start and the end of one run the end is newer, also where its time is the earlier one.
    An end from the mirror also gives the row the name the run has then, before it decides whether the run is a display.
    A run that has another name leaves its row like one whose proof changed, and the run it had replaced there comes back from the mirror (`agent_hub.pulls.handoff.uncover`), from the webhook route and from the build.
    A run without a proven App gets no row where the hub posted it as a display itself, or where it is unfinished and the mirror holds its end.
    A run that loses its proof on the webhook route gives back the row it had taken: the newest proven run of its name the mirror holds (`gh_check_run`) is stored there again.
    The reader does not see such a contradiction, so it leaves a run in the row a delivery gave it; of a run stored without its workflow it writes the row with the workflow and deletes the other, and `updated_at` goes with the run (its end, else its start, never older than a delivery named it).
    GitHub's answer decides over every row written before the reader asked; a newer state of a run, or a newer run of the name, that a delivery wrote after that stays, and `read_at` of the run never goes back.
    The CI of the head counts every check of the answer, but one such a newer run supersedes.
    Of the runs the answer leaves out it counts such a newer one, one whose end the read took from the mirror and that is proven by it, one that stands apart, and one whose place a newer run took that takes no run's row, since GitHub's list holds one run of a name and workflow alone.
    Such a newer run stands apart, is a display of the hub's App, or has another name since the reader asked.
    It also counts one that a read which asked at the same time or later counted (`counted_at`): an earlier read that is written last takes no result of that one back.
    Of these only the newer one a delivery wrote after the reader asked supersedes a check of the answer: each older one of its name and workflow, or of its name alone where its own workflow is not known.
    Where its workflow is not known, it supersedes none that a read which asked later still counted beside it, and none at all where a read that asked earlier knew it already (`known_at`): GitHub still named the older one after that, so both have a place.
    Nor does it where it did not pass and a still newer one of a known workflow supersedes it, since then no failure would be left to count.
    The same holds between two runs the answer leaves out, and between one it leaves out and a newer one it names of another or no known workflow: what a read that asked later counted beside each other supersedes one another in no earlier read that is written last.
    Two runs the answer leaves out that both stood apart until the read took their ends from the mirror count beside each other as well, unless the newer one came after the reader asked.
    A read therefore marks each run it counts with the time it asked (`counted_at`, the newest), also one a delivery brought since.
    It marks each run of its answer, and each it leaves out that had its row when it asked, as known (`known_at`, the first).
    It marks each run its answer names beside another run of the same name as paired (`paired_at`, the newest; all three migration `20270102084700_core_check_counted_at`): of the runs one answer paired none supersedes another in a read that asked earlier.
    A run that stands apart gets `paired_at` alone, which counts once its end proves it: a run of its name that the answer leaves out may only count because the run apart has its place, and then that one is its re-run.
    A delivery about the same run and its end from the mirror keep the marks, also in the row it moves to when its App is proven, but not under another name, also where GitHub's answer gives it, nor in a row apart; another run that takes the row loses them.
    `read_at` alone says how new the state of a run is, so a run that was counted does not look newer for it.
    Two limits stay until the next read: of two runs of a name without a known workflow only the newer has a row, so an earlier read written last shows the result of that one alone.
    And a run without a known workflow that no read has known, as one that stood apart before, looks new where its row was written after the reader asked, so it supersedes the older one the answer names.
    That holds too where a read that asked later counted both and a still later one counted the older one again, since `counted_at` keeps the newest time alone.
    A run that stands apart and that the answer leaves out, whose start a delivery wrote after the reader asked and whose end in the mirror proves it as passed, ends but stays apart while neither the hub nor the answer knows its workflow: it counts as passed and supersedes nothing.
    The reader then queues another read of the pull request or branch at once, and the first read that asked after that start gives the run its place.
    An older run of GitHub's list does not take the row of a newer one that was displaced so or just ended by the mirror and did not pass, and in the build of a merge commit of no newer one that failed.
    A run that proves later to be a display of the hub's App (ADR-3794) loses its row on the webhook route.
    Both take the transaction-level advisory lock of the commit's checks (`core_check_head:<repo_id>:<head_sha>`, `agent_hub.pulls.sync.lock_head`) before any row of its pull requests, branches or checks, since the route writes the check first and the reader the pull request first; the build takes it for GitHub's merge commit.
    The CI rollup of `core_pull` and `core_branch` counts the check runs and commit statuses of the head but the hub's own statuses (`agent_hub.pulls.derive`).
    That of `core_pull` also leaves out the status of a heavy check of the base's definition where the facts of the head name it (`core_pull_facts.facts`, `heavy_checks`, [ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md)); a branch has no base, so there it counts.
    A check suite is named by its app, so the webhook route keeps the suites of one app on one head (one per GitHub Actions workflow) in one row with `workflow` '', the newest suite winning; suites do not count in the rollup, and the reader writes the workflow names on its reads (a gap of ADR-1137, kept on purpose).
- Table: `core_review` **(new, ADR-1137)**
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `number`, `comment_id` NULL, `run` (1, 2), `head_sha` NULL, `result` (`no_defect`, `defects`, `invalid`), `defects` NULL (none exactly for `invalid`, above 0 exactly for `defects`), `model` NULL (run 2 only), `author`, `at`, `read_at`, `model_read`, `blocks_merge` boolean NULL, `record_id` NULL → `pull_record`
    `record_id` (migration `20261223134000_pull_records`, [pull request records](../pull-request-records.md)): the review record a row comes from instead of a comment; CHECK `core_review_source` exactly one of `comment_id` and `record_id`, unique index (`record_id`) WHERE `record_id` IS NOT NULL; every row before it has its comment.
    `model` is the model number every pass lane names alike, and `model_read` says that the reader read it; both come with migration `20261221172108_core_review_model`, and a reconciliation reads an open pull request with an unread Review 2 row of its head once more.
    `blocks_merge` (hub migration `20261221221500_core_pull_order_review2`, CHECK `core_review_blocks_merge`: set only on a valid Review 2 record, `run` 2 and `result` not `invalid`): whether the record blocks the merge as the guard reads its signal (`guard_copy._second_run_merge_signal`).
    The reader writes it in the row's own upsert (`pulls.store._write_reviews`, `blocks_merge_of`), so a re-read as Review 1 or invalid clears it.
    A reconciliation reads an open pull request whose current head has a valid Review 2 row with defects and no flag once more (`pulls.store.Stored.unflagged`, `pulls.reader._differs`); a row whose comment GitHub no longer lists is then marked blocking (`pulls.store.mark_unlisted`), so each pull request is read at most once for it.
  - Keys: UNIQUE (`repo_id`, `comment_id`), index (`repo_id`, `number`, `at`)
  - Notes: an A38 review comment on a pull request of a core repository, never its text (E-67); every overwrite is kept by `hub.keep_row()` (bump column `read_at`).
    Read with the hub's own copy of the A38 guard's parser (`agent_hub.pulls.a38_reviews`, ADR-1137 section 5).
    The coordinator counts only a Review 2 whose `model` is the one the approval policy requires for the base (ADR-1417, addendum of 2026-12-21).
- Table: `core_pull_facts` **(new, ADR-1316 P5)**
  - Columns: (`repo_id` → `core_repo`, `number`) PK, `org_id`, `head_sha` NULL, `base_ref` NULL,
    `facts` jsonb NULL (the facts of auto-merge in the words of `api/objects.json#/$defs/auto_merge_facts` without the keys, a link's named checks and `criteria`: flags, states, counts, the head's time, the merge methods; never a name, path or text; for a fork's head also `fork_approval`, six flags, ADR-1661 step 5),
    `checks_read` NULL (whether the check runs and statuses of the head and of GitHub's merge commit read),
    `merge_sha` NULL (GitHub's merge commit of the head), `failure` NULL (the code of the newest build when it failed), `built_at`, `source_read_at` (the reader's newest time of the `core_pull` row, `read_at` or `changed_at`, the build followed),
    `proven_at` NULL (until when the facts prove that a workflow of the head has no run, ADR-1661 section 5; null before the first build with it, which proves nothing; migration `20261231132600_core_pull_facts_proven_at`)
  - Keys: index (`built_at`); CHECK `head_sha`, `facts`, `checks_read` and `base_ref` all set or all null; CHECK `facts` or `failure` set
  - Notes: the facts of auto-merge the hub builds itself (migration `20261215213012_core_pull_facts`, `agent_hub.automerge.hubfacts`): one row per pull request a candidate link names, built by the job `pulls.read` with its read-only App when it has no row, its head moved, `core_pull.changed_at` is after `source_read_at`, or the build is older than 300 s.
    The flags of `fork_approval` (`hubfacts.FORK_APPROVAL`) are what the approval of a fork's held runs needs, among them `ci_unchanged`: the head changes no workflow, no action and not `.github/pr-guard.json`, and `reviews_on_head`: no review comment counts through the visual baseline carry of an earlier head.
    The release pull request `staging` -> `main` of DFXswiss/agent also has `ignored_checks`: GitHub's IDs of the check runs (`runs`) and of the check suites (`suites`) of the workflows the trusted lifecycle ignores, and `red_checks` without them (ADR-1821 section 12).
    Since 2026-12-31 it also has `skipped` where the build left some out: the check runs of the skipped runs of workflows the base no longer has, never their suites (ADR-695, addendum of 2026-12-31).
    Where the platform runs a repository's light checks and the `.agent/ci.json` at the tip of the base branch names heavy ones, `heavy_checks` holds their contexts (`agent/<name>`, sorted).
    None runs in the CI, so the stored CI of the pull request, a workgroup's `checks_green` and a link's named checks leave their statuses out ([ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md)); without the key every status counts.
    The decision takes them only while they are fresh (`hubfacts.fresh`: exactly the current head, no failure, at most 600 s old, `changed_at` not after `source_read_at`, the reader not throttled, no read error, no failed read but GitHub's rate limit).
    The check runs and statuses are not copied here (E-67): a link's named checks are computed from `core_check` - the reader's rows of the head and the build's rows of `merge_sha`, written there once by the build.
    Every overwrite is kept by `hub.keep_row()` (bump columns `built_at`, `source_read_at`, `proven_at`); in the clear like every table of ADR-1137 section 8.
- Table: `core_pull_build_hour`
  - Columns: (`hour`, `job` CHECK in (`pulls.read`,`pulls.ready`), `trigger` CHECK in (`retry`,`moved`,`changed`,`aged`,`renewal`,`asked`), `mirror` CHECK in (`whole`,`part`,`checks`,`none`),
    `reason` (empty exactly for `whole`, else one of 17 fixed words), `missing` (empty except for `part`: a comma list of `comments`, `reviews`, `timeline`, `head`, `flows`),
    `outcome` CHECK in (`kept`,`renewed`,`superseded`,`moved`,`failed`,`held`)) PK, `builds` bigint, `requests` bigint, `counted` bigint, `not_modified` bigint
  - Keys: CHECK `counted` and `not_modified` together at most `requests`
  - Notes: every build of the facts of auto-merge and every renewal without one, per hour, with its requests to GitHub (class `additive`; ADR-2939 "What a build cost and why it ran", hub migration `20261227154315_core_pull_build_hour`).
    Written by the job `automerge.build_hours` every 10 seconds (`agent_hub.automerge.buildhours`, which defines each word); no endpoint reads it; not exported.
- Table: `core_pull_change` [AO] **(new, ADR-1137)**
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `number`, `at`, `kind` (`opened`, `merged`, `closed`, `reopened`, `head`, `draft`, `mergeable`, `ci`, `review`, `class`, `comment`, `task`), `from_value` NULL, `to_value` NULL,
    `cause` (`delivery`, `read`, `reconcile`), `delivery_seq` NULL (set exactly for `delivery`)
  - Keys: index (`at`, `id`), index (`repo_id`, `number`, `at`) WHERE `kind` = `merged` (TASK-GLANCE, migration `20261214225800_core_pull_change_merged`); index (`repo_id`, `number`, `at`, `id`) for the feed of a person's ignored pull requests (ADR-1035 amendment 1, migration `20261214222314_core_pull_ignore`)
    Also the index (`repo_id`, `number`, `kind`, `at`) INCLUDE (`to_value`) WHERE `kind` IN (`reopened`, `draft`) for the open cycle and the shown transition of the hub's pull request orchestration (ADR-1661 section 8, hub migration `20261218203050_core_pull_change_cycle`)
    Also the index (`repo_id`, `number`, `at`, `id`) INCLUDE (`from_value`) WHERE `kind` = `head` for the heads a pull request left, read by the hub's pull request orchestration (ADR-1661 section 8, hub migration `20261219081756_core_pull_change_head`)
  - Notes: every change of a core pull request the hub writes, the change feed of ADR-1137 section 7; append-only (`hub.refuse_change()`, E-66).
    The job `glance.stages` reads the stored merges of the release pull requests through the second index.
- Table: `core_pull_task` [AO] **(new, ADR-1137)**
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `number`, `task_id`, `session_id` NULL, `operation_id` NULL, `role` NULL (a role of `pr_involvement`), `source` (`operation` with a role and an operation, `title` without), `at`,
    `pull_id` NULL (GitHub's ID of the pull request a `created` or `adopted` row named, check `core_pull_task_pull_id_check`; migration `20261231054500_core_pull_task_pull_id`, ADR-695 addendum of 2026-12-31:
    a creation counts for an exemption only as the creation of the pull request the mirror holds under that ID with the reader's creation time and author's login, without one only by the times, `at` being the hub's receive time of the end,
    and never when it names another ID than `core_pull.github_id` (addendum of 2027-01-02, which names the gap that stays); a row of anybody else counts against it whatever it names, `agent_hub.automerge.admins.creation_counts`)
  - Keys: index (`repo_id`, `number`, `at` DESC)
  - Notes: the task links of a core pull request (ADR-1137 section 6); append-only (`hub.refuse_change()`, E-66).
    A row that makes the rule name a task sets `core_pull.claimed` of its pull request (trigger `core_pull_task_claims`); closing or reopening a task sets it anew for its working rows (trigger `task_core_pull_claims`).
    A row of `source` `operation` is written with a new device involvement row that names the pull request in the clear (`POST /v1/device/pr-involvement` with `pull`), under that row's ID (the operation's), for a session of the organization of `AGENT_HUB_CORE_REPOS_ORG` and a listed repository;
    an `adopted` row that becomes `created` writes one more, of the role `created`, under a new ID.
    A row of `source` `title` is written by `agent_hub.pulls.tasks.link_title` when a title's prefix of 8 hex digits names exactly one task of the organization.
    The responsible task (`agent_hub.pulls.tasks.responsible`), the rule of ADR-1137 §6 (the owner's requirement of 2026-12-14, point 3), the first that applies (`via`): the task of the newest `created` row while it is not closed (`created`);
    else the newest open task with a row in a working role, the conflict watch's rule (`watch.WORKING_ROLES`; never a `read` row alone) (`working`);
    else the closed task of the newest `created` row (`created_closed`);
    else the newest `title` row or the match of the stored title (`title`); else none.
    A row whose task no longer exists is skipped.
    The read routes of the pull requests (ADR-1137 §7, `agent_hub.pulls.read`) answer this task: they join the same rule (`agent_hub.pulls.tasks.responsible_join`) into their one statement.
    Index (`task_id`, `at` DESC) for the pull requests of a task (TASK-GLANCE, migration `20261214173809_core_pull_stages`); `core_pull` has an index (`org_id`, `left(title, 11)`) for the title rule and (`repo_id`, `merged_at`) WHERE `state` = `merged`.
- Table: `pull_record` [AO] **(new, [pull request records](../pull-request-records.md))**
  - Columns: `id` PK, `org_id`, `wg_id`, `repo_id` → `core_repo`, `number`, `kind` (`review`, `local_ci`, `visual_review`, `release`, `closing`, `notice`), `head_sha`, `session_id` NULL, `task_id` NULL, `at`,
    `run` smallint NULL (1, 2), `passes` smallint NULL (1 to 5), `models` text[] NULL (1 to 8 model numbers, one per lane in lane order), `blockers`, `todos`, `hints` smallint NULL (the findings per class, together at most 50)
  - Keys: unique (`repo_id`, `number`, `head_sha`, `run`) WHERE `kind` = `review` (`pull_record_review`); index (`repo_id`, `number`, `head_sha`, `kind`, `at`, `id`) (`pull_record_head`); index (`repo_id`, `number`, `at`, `id`) (`pull_record_by_pull`);
    CHECK the six facts of a review set exactly on a `review` record (`pull_record_review_facts`), the giver (`pull_record_giver`, replaced by migration `20261223201000_pull_record_codes`: a `closing` record has no session, a `notice` has one exactly when a session gave it, every other kind has one), a session's record names its task (`pull_record_task`)
  - Notes: since migration `20261223134000_pull_records`: the clear half of one record of the platform about a core pull request at one head; its sealed half (summary, findings with file and line, prompt, evidence) is an event of the workgroup whose reference is the row's ID, as a milestone's checklist item.
    A record the hub gives (`closing`, the hub's `notice`) has no sealed half; a session's `notice` has one, the sealed parameters of its operation, which the hub never opens.
    The records of the kinds `review`, `local_ci`, `visual_review` and `release` are written by `agent_hub.records.store.insert_record`, with a review's findings and to-dos in one transaction; nothing calls it while the switches `pull_records`, `task_todos`, `finding_classes` and `records_decide` are off.
    The records of the kinds `closing` and `notice` are written by `agent_hub.records.hub_records` (`closing`, `notice`, `SessionNotice.store`), one `INSERT ... SELECT` each, in the transaction of what they record.
    Append-only (`hub.refuse_change()`, E-66): a newer record of a kind at a head stands beside the older one; the uniqueness of the review record of a run and head replaces the claim of the one review comment of a head (ADR-1145).
  - Columns of a local CI record (migration `20261223200500_pull_record_local_ci`, [pull request records](../pull-request-records.md), "The local CI record"), each NULL without default, set exactly on a `local_ci` record (`pull_record_local_ci_facts`):
    `base_sha` text (a SHA), `ran_at` timestamptz, `runner_version` integer NULL also there (>= 0, the hub's `device.runner_version` of the registering device), `ci_private` boolean, `ci_omitted` text NULL also there (`markdown`, `readme`, `guard_docs`);
    `ci_jobs` text[] (job IDs, at most 32), `ci_outcomes` text[] (`pass`, `fail`, `error`, `timeout`, `not_applicable`), `ci_exits` integer[], `ci_durations_ms` integer[] (>= 0), `ci_timeouts_ms` integer[] (> 0) and `ci_digests` text[] (64 lower-case hex digits each, `pull_record_ci_digests`), one element per job in the report's order, the six of equal length, without NULL elements.
    `ci_digests` holds per job the SHA-256 of its definition the run executed (its ID, name, command and exact time limit in seconds, `agent_cli.local_ci_gate.job_digest`), which the reader compares with the trusted policy's job.
    Unique (`repo_id`, `number`, `head_sha`, `ran_at`, `session_id`) WHERE `kind` = `local_ci` (`pull_record_local_ci`): a session records each run at a head once, and the records of a head are read by it newest run first (`agent_hub.records.device_local_ci`).
    No command, job name, output or file is kept.
    Exported with its organization.
  - Codes and login of a closing and a notice record (migration `20261223201000_pull_record_codes`, [pull request records](../pull-request-records.md), "Closing and notice records"), each NULL without default: `codes` text[] NULL (codes of `agent_hub.records.lists.RECORD_CODES`), `login` text NULL (a GitHub login).
    The closed list of the codes: `finished`, `review1_carried`, `review2_carried`, `told`, `started`, `gave_up`, `waits_for_person`, `review2_model`, `closed`, `waits_for` (`pull_record_code_list`).
    CHECK one to three distinct codes, a session's record only `closed` and `waits_for`, the hub's never those two (`pull_record_codes`); codes only on a `closing` or `notice` record (`pull_record_code_kinds`).
    CHECK a login only as a GitHub login beside `waits_for` or `waits_for_person` (`pull_record_login`), and `waits_for` always with its login (`pull_record_waits_for`).
    Unique (`repo_id`, `number`, `head_sha`) WHERE `kind` = `closing` AND `codes` IS NOT NULL (`pull_record_closing_once`): one closing record with codes per pull request and head, the duplicate rule of the hub's closing (`ON CONFLICT DO NOTHING`).
    A record written before names no codes, and the page words it by its kind alone.
  - Release facts (migration `20261223201500_pull_record_release`): `release_type` text NULL (`release_review`, `security_review`), `release_outcome` text NULL (`pass`, `fail`), `release_findings` smallint NULL (0 to 1000), `release_base` text NULL (1 to 255 bytes, the base branch the hub kept).
    All four are set exactly on a `release` record: the count and the base by the kind (`pull_record_release_facts`), the type and the outcome with the count (`pull_record_release_pair`), and a `pass` has no findings (`pull_record_release_pass`), so each CHECK names only the values of its own columns.
    Unique (`repo_id`, `number`, `head_sha`, `release_type`, `task_id`) WHERE `kind` = `release` (`pull_record_release`, since migration `20261226105959_release_review_run` with the task): one release record of each type per head and task, so the review after a failed one at the same head has its own;
    written by `agent_hub.operations.release_records` behind `pull_records` and `pull_records_release`.
  - Visual facts (migration `20261223202000_pull_record_visual`, [pull request records](../pull-request-records.md), "The visual review as a record"), each NULL without default: `visual_base_sha` text (a SHA, never `head_sha`), `visual_result` text (`approved`, `rejected`), `visual_defects` smallint (0 to 50), `visual_files` smallint (1 to 100), `visual_digest` text (a SHA-256 in hex).
    All five set exactly on a `visual_review` record: four by the kind, with the reviewed head unlike `head_sha` (`pull_record_visual_facts`), the result with the defects (`pull_record_visual_pair`), and an approval exactly without a defect (`pull_record_visual_approval`).
    No index of its own: the newest visual record of a head is read through `pull_record_head`; written by `agent_hub.operations.review_records` (`review.verdict`) behind `pull_records` and `pull_records_visual_review`.
  - `pull_id` NULL → `pull_record_pull` (migration `20261223213000_pull_record_pull`): a record of a pull request outside the core repositories names its row instead of a repository; CHECK `pull_record_place` exactly one of `repo_id` and `pull_id`.
    Unique (`pull_id`, `head_sha`, `run`) WHERE `kind` = `review` (`pull_record_outside_review`); index (`pull_id`, `head_sha`, `kind`, `at`, `id`) (`pull_record_outside_head`) and (`pull_id`, `at`, `id`) (`pull_record_outside_by_pull`), both WHERE `pull_id` IS NOT NULL.
  - `automerge_class` text NULL without default (migration `20261224090002_pull_record_automerge_class`, [pull request records](../pull-request-records.md), "Shapes"): the auto-merge class a review record confirms (`bugfix`, `feature_off`, `tests`; `agent_hub.records.lists.AUTOMERGE_CLASSES`), NULL for none.
    CHECK only on a record with a run, which only a review record has (`pull_record_automerge_class_review`), so the CHECK names no value of another column's list.
    Written by `agent_hub.operations.review_records` (`review.verdict`) behind `pull_records`, read with its row into the record's answer and, while `records_decide` is on, by the review columns of the decisions (`agent_hub.automerge.review_columns`, the class the counted record of each run confirms, through `pull_record_review` and `core_review_record`); no index of its own.
  - A review carried over to a later head (migration `20261226150000_review_carry`, [ADR-2930](../adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md)): the kind `carried_review` with `carried_from` → `pull_record`, `carried_head` text (the reviewed SHA, never `head_sha`) and `carried_proof` (`patch`, `lists`), the three set exactly on such a record (`pull_record_carried_facts`).
    Unique (`repo_id`, `number`, `head_sha`, `run`) WHERE `kind` = `carried_review` (`pull_record_carried`), and unique (`pull_id`, `head_sha`, `run`) of the same kind (`pull_record_outside_carried`).
    It has the run, passes, models and `automerge_class` of its review and no findings; written by `agent_hub.records.store.carry_record`.
- Table: `pull_record_wait` [AO] **(new, [ADR-4405](../adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md))**
  - Columns: `operation_id` uuid PK, `org_id` uuid, `first_at` timestamptz
  - Notes: since migration `20261229224200_pull_record_wait`: when a verdict that waits for an observation of the hub first came, in the hub's own time (`agent_hub.records.awaited`).
    Written once, after the registration it belongs to was rolled back, so it names an operation the hub may not hold and has no reference; read by its key alone.
- Table: `pull_record_comparison` [AO] **(new, [ADR-2930](../adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md))**
  - Columns: (`record_id` → `pull_record`, `head_sha`) PK, `org_id`, `repo_id` → `core_repo` NULL, `pull_id` → `pull_record_pull` NULL, `number`, `run` smallint (1, 2), `reviewed_head`, `old_base` and `new_base` NULL, `proof` NULL (`patch`, `lists`), `reason` NULL (`own_commit`, `other_branch`, `too_many`, `own_change`, `too_large`, `unreadable`, `retargeted`), `at`
    `old_base` is the old merge base of the oldest merge since the reviewed head and `new_base` the new one of the last merge compared; without a merge both are that of the head
    `lists` says that only CSV files, or Markdown files in conflict, differ beside the same change ([ADR-3588](../adr/3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md))
    `kept_base` text NULL (migration `20261227142100_comparison_kept_base`, [ADR-3099](../adr/3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)): the tip of the base branch the comparison read, where GitHub's history read after it names no change or rewrite of that branch; NULL for every row from before it
  - Keys: CHECK exactly one of `proof` and `reason` (`pull_record_comparison_outcome`), both merge bases with a proof (`pull_record_comparison_bases`), exactly one of `repo_id` and `pull_id` (`pull_record_comparison_place`)
    Unique (`repo_id`, `number`, `head_sha`, `run`) (`pull_record_comparison_head`) and (`pull_id`, `head_sha`, `run`) (`pull_record_comparison_outside`)
  - Notes: since the same migration: the hub's comparison of a head with the head a clean review names, written once by `agent_hub.pulls.review_carry` outside every request.
    Exported with its organization.
- Table: `pull_record_pull` **(new, [pull request records](../pull-request-records.md), last step)**
  - Columns: `id` PK, `org_id`, `wg_id`, `repo` (`owner/name` in lower case), `number`, `head_sha`, `task_id` → `task`, `head_at`, `open_blockers` and `todos_left` integer NOT NULL default 0 (each CHECK >= 0), `created_at`, `updated_at`
  - Keys: unique (`org_id`, `repo`, `number`) (`pull_record_pull_key`); index (`org_id`, `repo`, `head_sha`) (`pull_record_pull_head`, migration `20261224090004_pull_record_pull_head`), the read of a head without a number of `GET /v1/device/core-reviews/{owner}/{name}/{head}`
    Index (`org_id`, `head_at`) (`pull_record_pull_head_at`, migration `20261226150000_review_carry`), the pass that compares new heads (ADR-2930), of the hub before `pull_record_pull_head_named`
    Index (`org_id`, `GREATEST(head_at, head_moved_at)`) (`pull_record_pull_head_named`, migration `20261229161742_pull_record_pull_head_read`), the same pass since then
  - Notes: since migration `20261223213000_pull_record_pull`: one pull request outside the core repositories of one organization, behind the switch `pull_records_all_repositories`.
    Written only from the involvement rows of `github.create_pull_request`, `github.push` and `github.rebase` (role `rebased`, its new head) a device registers (`agent_hub.records.outside.note`), never from a review: head and task as the device names them, an older registration that arrives later changes nothing (`head_at`).
    The counts are changed by `agent_hub.records.store.insert_record` in the transaction of a review record, and by a new head; no read counts.
    Never deleted; every change is kept in `row_history` (trigger `pull_record_pull_history`, E-66), a change of `updated_at` alone keeps no version.
    Exported with its organization.
  - Since migration `20261224101011_pull_record_pull_hub`, behind the switch `pull_records_outside_hub`, all NULL without a default: `state` text, `facts` jsonb (CHECK an object) and `read_at` timestamptz, the hub's own read (`agent_hub.records.outside_read`).
    `state` has the CHECK `open`, `closed`, `merged` or `out_of_scope`, the last for a repository the hub does not read, due again at a new head and, since `20261224133446_pull_record_pull_recheck`, every half hour for a week.
    `ready_head` text (CHECK a full SHA), `ready_operation` uuid, `ready_actor` bigint (CHECK > 0), `ready_at` timestamptz and `ready_outcome` text (CHECK `^[a-z][a-z0-9_:]{0,63}$`): the Ready check H3e accepted and what the job `records.outside_write` made of it; head, operation and time all or none (CHECK `pull_record_pull_ready`).
    Partial indexes `pull_record_pull_due` (`org_id`, `read_at` NULLS FIRST, `id`) of the rows open or unread, or with a new head, and `pull_record_pull_ready_due` (`ready_at`, `id`) of the Readies without an outcome.
    The history trigger also keeps no version for a change of `read_at` alone.
  - Since migration `20261224111500_pull_record_pull_light`, behind the same switch, all NULL without a default: `light_head` text (CHECK a full SHA) and `light_at` timestamptz, both or none (CHECK `pull_record_pull_light`), the start of the light checks a clean Review 1 record of the head asked for.
    `light_outcome` text (CHECK `^[a-z][a-z0-9_:]{0,63}$`): what the job `records.outside_light` made of it.
    With the outcome `done`, `light_at` becomes the time the start was sent or, when later, that of the read the row keeps by then, also of one that began after the start; a read written after the outcome moves it on only when it began before it.
    No read up to `light_at` tells the checks of the start.
    `read_due_at` timestamptz: the time the hub's last read named for the next one, a minute while the row is busy, else half an hour (`agent_hub.records.outside_read`, "The read budget").
    Partial index `pull_record_pull_light_due` (`light_at`, `id`) of the starts without an outcome.
    `pull_record_pull_due` is made anew as (`org_id`, `read_due_at` NULLS FIRST, `id`) of the rows open or unread, with `pull_record_pull_changed` (`org_id`, `read_at`, `id`) of the rows whose `updated_at` or `head_at` is after `read_at`, and `pull_record_pull_compare` (`ready_at`, `id`) of the Readies GitHub answered without their head once a later read named facts (`ready_outcome` `compare`).
    The history trigger also keeps no version for a change of `read_due_at` alone.
    Since migration `20261224121328_pull_record_pull_merge` (#2558), behind the same switch with `merge_executor`, the hub's merge of such a pull request (`agent_hub.records.outside_merge`):
    `merge_head` text (a SHA), `merge_base` text (1 to 255 characters) and `merge_facts` jsonb (an object): the head, the base and the facts of auto-merge of the last build, all three set or none (`pull_record_pull_merge`).
    A head without any check has no build: while it is held `held:no_checks`, `merge_head` and `merge_base` are those of the hub's newest read, `merge_facts` is `{}` and `merge_built_at` the time of the hold; the end of that hold empties these four and `merge_failure` (`agent_hub.records.outside_merge.BARE`, `CHECKED`).
    `merge_failure` text (CHECK `^[a-z][a-z0-9_:]{0,63}$`): why the last build kept none, or `held:<reason>` why the hub asks nothing for the build, written with the build or by the job (`held:asked`: the head was asked before and that request ended without the merge).
    `merge_built_at` timestamptz: the time of the last build; `merge_asked` text (a SHA): the head the job last asked the merge executor for, so it asks once per head.
    Partial index `pull_record_pull_merge_due` (`org_id`, `updated_at`, `id`) of the open rows the last read names no draft, green and mergeable, and `pull_record_pull_merge_ready` (`merge_built_at`, `id`) of the open rows with a build and no failure.
    The history trigger keeps no version for a change of the six columns alone, and `hub.merge_request.origin` also admits `records_outside`.
    Since migration `20261229161742_pull_record_pull_head_read` ([ADR-4405](../adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md)):
    `head_read_at` timestamptz NULL: the start of the newest read of the hub's own that named the head the row keeps, never of a session's read; the history trigger keeps no version for a change of it alone.
    `head_seen_at` timestamptz NULL: when the hub accepted the session's read that moved the row to its head.
    `registered_at` timestamptz NULL: the time of the newest registration while a session's read alone names the head, null otherwise; `head_at` is then 1970, so the hub before ADR-4405 does not compare the row's reviews and reads nothing of GitHub because of a verdict.
    The trigger `pull_record_pull_registered` (BEFORE UPDATE, per row) compares a registration that hub writes with `registered_at`: one that ended no later changes nothing, a newer one takes the row and empties the column.
    `head_seen_at` makes no row due for a read of the hub, and while `registered_at` is set the comparison of earlier reviews (`agent_hub.pulls.review_carry`) waits for the hub's own read of the head or a registration that names it, however late that one arrives.
    `head_confirmed_at` timestamptz NULL: when the hub accepted the newest session's read that named the head the row kept already; no older read moves the row, it makes no row due, and the history trigger keeps no version for a change of it alone.
    `head_moved_at` timestamptz NULL: the start of the hub's own read that moved the row to its head or confirmed one a session's read alone had named.
    `left_read_at` timestamptz NULL: the newest of `head_read_at`, `head_seen_at`, `head_confirmed_at` and `head_moved_at` the row has lost with a head it left; it orders the reads and keeps no head against a registration.
    The trigger `pull_record_pull_left` (BEFORE UPDATE, per row) empties each of these four that the write does not set, in every write that changes `head_sha`, whichever hub code writes, so none of them ever speaks for another head than the kept one.
    `noted_by` uuid NULL: the operation of the newest registration, whose row of `pr_involvement` carries the opaque tag of the pull request, so a session's read is proven to be one of the same pull request; null on an older row.
    `head_observed` text NULL and `head_observed_at` timestamptz NULL: the head and the time of the hub's newest read that showed one, once a later read that failed or showed none emptied `facts`.
    The trigger `pull_record_pull_observed` (BEFORE UPDATE, per row) writes them, whichever hub code reads, so no session's read older than that read moves the row, also after a rollback; until then `facts` and `read_at` say the same.
    A read moves `head_sha` to the head GitHub named only when it began after the newest read and at least five minutes after the newest registration; no read changes the time of the newest registration (`registered_at`, else `head_at`), so a registration that arrives after a read is compared with registrations alone.
  - Since migration `20261224133446_pull_record_pull_recheck`, behind the same switch: `pull_record_pull_due` is made anew on every row that is not merged, so a closed row and one `out_of_scope` are read again every half hour, until `read_due_at` is `infinity` after a week without a change.
    Partial indexes `pull_record_pull_ready_claimed` (`updated_at`, `id`) of the Readies `claimed` or `reverting` and `pull_record_pull_light_claimed` (`updated_at`, `id`) of the starts `claimed`, which the jobs settle after a stop of the hub.
  - Since migration `20261224160514_pull_record_pull_merge_built` (#2598), behind the same switch: `pull_record_pull_merge_due` is made anew as (`org_id`, `merge_built_at` NULLS FIRST, `id`) over the same rows, so the reader builds a row never built first, then the oldest build.
  - Since migration `20261231183000_pull_record_pull_hold` (#4788), all NULL without a default: `hold` text, `hold_at` timestamptz and `hold_by` text (CHECK `person` or `hub`), why the hub does not merge the pull request as its page shows it, since when and who can.
    The trigger `pull_record_pull_shown` (BEFORE INSERT OR UPDATE, per row) derives the three in the write that changes what they follow from, and ignores what a writer sends for them.
    Only a read that names the kept head counts; after one that failed or names another head the hold shown before stays while its own cause stands at that head, and none appears.
    `merge_by` and `refused_by` text (CHECK `person` or `hub`): who can merge the held build, and who after a write GitHub or the hub's writer refused, judged when each is kept.
    `hold_moved_at` timestamptz: the start of the transaction that changed the hold last, by which its writer finds the rows to announce (partial index `pull_record_pull_hold_moved`).
    The history trigger keeps no version for a change of these six alone.
  - Since migration `20270101005000_pull_record_pull_opt_out` (#4791): partial index `pull_record_pull_opt_out` (`org_id`, `id`) of the open rows held for a link set `off` (`merge_failure` `held:opt_out`), by which a person's setting and the job `records.outside_follow` end the holds no `off` holds any more (`agent_hub.merging.requests.RELEASE`).
  - Since migration `20270101014500_pull_record_pull_by_person` (#4956): `by_person` boolean NOT NULL DEFAULT false, whether a link set `off` or a creation by no admin leaves the merge to a person; then `hold_by` is `person` whatever `merge_by` and `refused_by` say.
    Each hold writes it, and so does every setting of a link, every change of the organization's admins and every pass of the job `records.outside_follow` (`agent_hub.records.outside_follow.FOLLOW`, at most 50 rows at once), by the partial index `pull_record_pull_hub_merges` (`org_id`, `id`) of the shown holds after which the hub may merge.
    The history trigger keeps no version for a change of it alone.
    The migration also gives the held builds that `20261231183000_pull_record_pull_hold` had cleared their reason and time back, from their newest audit row `pr.merge_held`, and marks every held row as changed, so it is judged again once it is ready.
  - Since migration `20270101062000_pull_record_pull_judged_again` (#4999): `merge_by` and `refused_by` `person` of the holds from before `by_person` are NULL again, since they also said what `by_person` says now; of a closed pull request too, whose hold shows again and is judged once it is reopened.
    The job `records.outside_follow` judges them from the facts of the row (`agent_hub.records.outside_merge.judge_again`), by the partial index `pull_record_pull_unjudged` (`org_id`, `id`) of the shown holds without that part.
    Partial index `pull_record_pull_not_admin` (`org_id`, `id`) of the open rows held for the role of their person (`merge_failure` `held:not_admin`), whose holds the same job ends once the person is an admin or a merge owner (`agent_hub.records.outside_follow.ADMIT`).
  - Since migration `20270101183500_pull_record_pull_no_checks` (#5294): partial index `pull_record_pull_no_checks` (`org_id`, `id`) of the open, ready and mergeable rows for whose head GitHub names no check, by which the same job holds one right after the review record that finished it (`agent_hub.records.outside_merge.FINISHED_LATER`).
  - Since migration `20270101213000_pull_record_pull_no_checks_held` (#5393): partial index `pull_record_pull_no_checks_held` (`org_id`, `id`) of the open rows held `held:no_checks`, by which that job ends such a hold once a check, a start of the light checks or a merge blocker is known, also while a failed read left no facts.
- Table: `pull_finding` [AO] **(new, [pull request records](../pull-request-records.md))**
  - Columns: (`record_id` → `pull_record`, `position` smallint 1 to 50) PK, `org_id`, `class` (`merge_blocker`, `task_todo`, `hint`), `harm` NULL (`build`, `regression`, `security`, `data`, `money`, `rule`, `false_rule`), `todo_id` NULL → `task_todo_item`
  - Keys: CHECK `harm` set exactly for a `merge_blocker` (`pull_finding_harm`), `todo_id` only on a `task_todo` (`pull_finding_todo`)
  - Notes: since the same migration: one finding of a review record, its text sealed; `todo_id` the to-do it opened, or the done to-do it opened again, of the task responsible for the pull request.
    Append-only; exported with its organization.
- Table: `task_todo_item` **(new, [pull request records](../pull-request-records.md))**
  - Columns: `id` PK, `org_id`, `wg_id`, `task_id` → `task`, `position` (>= 1), `origin` (`order`, `review`, `person`, `session`), `record_id` NULL → `pull_record`, `record_position` smallint NULL, `repo_id` NULL → `core_repo`, `number` NULL (the four set exactly for `review`),
    `session_id` NULL (set for `session`), `created_by` NULL (set for `person`), `created_at`, `state` (`open`, `done`, `dropped`), `state_at`, `done_repo_id` NULL → `core_repo`, `done_number` NULL, `done_head_sha` NULL (the three set exactly for `done`), `done_session_id` NULL, `done_by` NULL (one of them at least for `done`, none otherwise), `dropped_by` NULL (set exactly for `dropped`)
  - Keys: unique (`task_id`, `position`) (`task_todo_item_position`); index (`record_id`, `record_position`) WHERE `record_id` IS NOT NULL (`task_todo_item_record`); index (`repo_id`, `number`, `id`) WHERE `repo_id` IS NOT NULL (`task_todo_item_pull`, the to-dos a pull request left, newest first)
  - Notes: since the same migration: one to-do of a task, its text a sealed event of the workgroup whose reference is the row's ID; written only by `agent_hub.records.store` (a review's to-dos in the transaction of its record), each change of its state with `task.open_todos` in one transaction, the task's row first.
    Never deleted; every change of a watched column is kept in `row_history` (trigger `task_todo_item_history`, E-66).
    Exported with its organization.
    `pull_id` NULL → `pull_record_pull` (migration `20261223213000_pull_record_pull`): a review's to-do of a pull request outside the core repositories names its row instead of `repo_id`; CHECK `task_todo_item_review` names exactly one of the two for a review's to-do, none otherwise; index (`pull_id`, `id`) WHERE `pull_id` IS NOT NULL (`task_todo_item_outside`).
    `done_pull_id` NULL → `pull_record_pull` (same migration): a to-do done in a pull request outside the core repositories names its row instead of `done_repo_id`, the head checked against the row's head and the row's task the to-do's task.
    CHECK `task_todo_item_done` names exactly one of the two with number and head for `done`, none otherwise; the trigger `task_todo_item_history` watches the column as well.
    `text_event_id` uuid NULL (migration `20261224004804_todo_text_event`): for a to-do of origin `order`, the ID of the event `task.todo` the task's creation stored as its text (`POST /v1/tasks`, switch `task_todos`), set at the insert and never changed; CHECK `task_todo_item_text_event` allows it only for `order`.
    A to-do of origin `order` has as `created_by` the signing author of its creation (the person, or the person's agent with its own identity), the author of its text's event; the responsible person is the task's `owner_id`.
- Table: `core_pull_ignore` **(new, ADR-1035 amendment 1 as ADR-1137 re-keys it)**
  - Columns: `id` PK, `org_id`, `user_id`, `core_pull_id` → `core_pull`, `created_at`, `removed_at` NULL, `removed_by` NULL (both or neither)
  - Keys: UNIQUE (`user_id`, `core_pull_id`) WHERE `removed_at` IS NULL
  - Notes: a core pull request a person ignores in their own reads (hub migration `20261214222314_core_pull_ignore`): at most 500 active per person and organization; the reads of ADR-1137 section 7 leave it out of that person's counts, list and feed; a removal is a mark (a choice of this design).
- Table: `core_pull_next` **(new, ADR-3368)**
  - Columns: `pull_id` PK → `core_pull`, `org_id`, `wgs` uuid[] (the workgroups `work` names: of the task and of the merge request), `work` jsonb, `outside` jsonb, `changed_at` timestamptz; writer grants SELECT, INSERT, UPDATE
  - Notes: what happens next on each open pull request, as a hub from before `core_pull_shown` held it writes and answers it (hub migration `20261228113748_core_pull_next`, [KONZEPT E-101](../KONZEPT.md#e-101)): `work` for a caller who reads all of `wgs`, `outside` for every other one.
    Since `20261229140500_pull_figures` the hub neither writes nor reads it; it stays for the hub of the release before, during a deployment and after a rollback.
    Derived, so a replaced row is not kept (§2.10, class `3c`) and no export carries it: a restored hub works it out again.
- Table: `core_pull_shown` **(new, ADR-1516 section 13)**
  - Columns: `pull_id` PK → `core_pull`, `org_id`, `repo_id`, `number`, `counted`, `state`, `rank` (the place of `state` in `sort=state`), `blockers` text[], `next`, `age_hours` (0, 24, 72, 168 or 720), `release`, `task_id`, `wg_id`, `person_id` (all three or none), `created_at`, `changed_at`, `wgs` uuid[], `work` jsonb, `outside` jsonb, `stored_at`, `merge_hold` jsonb NULL
    The writer has the grants SELECT, INSERT, UPDATE.
  - Keys: index (`org_id`, `created_at` DESC, `pull_id` DESC) WHERE `counted` (`core_pull_shown_counted`)
  - Notes: what the lists of open pull requests show of a row and select it by (hub migration `20261229140500_pull_figures`, as `core_pull_counted`, `core_pull_figure` and the three `core_pull_open_*` tables below), written by the job `coordinator.next_steps` (`agent_hub.coordinator.nextstore`, `agent_hub.pulls.shown`) when it changed.
    `work` is what happens next on it (ADR-3368) for a caller who reads all of `wgs` (the workgroups `work` names: of the task and of the merge request), `outside` the answer for every other one.
    `merge_hold` (hub migration `20261231000500_core_pull_shown_merge_hold`) is the condition of the hub's merge that holds a `waiting` one whose reviews, checks and merge state are clean (ADR-1869 section 7), null for every other.
    `counted`: open, of a repository of the overview setting with a current count; an ended pull request keeps its last row, no longer counted.
    This table and those five are derived (§2.10, class `3c`) and in no export: a restored hub works them out again.
- Table: `core_pull_counted` **(new, ADR-1516 section 13)**
  - Columns: `org_id` PK (no FK), `repos` jsonb (`[{name, id, current, worked_at, uncounted, settled_at}]` in the setting's order), `size`, `uncounted`, `known`, `counted_at` NULL; writer grants SELECT, INSERT, UPDATE
  - Notes: the repositories of the setting and whether each has a current count; `size` is their number, `uncounted` the number of those without one, and `known` says that at least one has one, so the totals are known.
    The entry's own `uncounted` says whether the entry is one of that number, so `GET /v1/orgs/{org}/pulls/open-counts?show=uncounted` names exactly these from the stored row (contracts/changes/PULLS-UNCOUNTED-REPOS.md).
    An entry that stands after the setting's only for the pull requests the platform created is none of them, and an entry a hub from before stored has no such key until the next pass of the job.
    A row without that key names none of them, and the answer to `show=uncounted` says so (`uncounted_named` false) instead of an empty list that would read as none.
    A repository gets a current count from a pass that worked out every open pull request of it while its read is current; `worked_at` is the time of the last such pass, null before the first one.
    It keeps the count while its read is current and `worked_at` is at most 10 minutes back; once lost, only such a pass gives it back.
    So the last facts of a pull request the hub cannot work out again are shown as present ones no longer than that.
    `counted_at` is when a pass last worked out every open pull request of the repositories with a current read and checked the figures against the rows.
    The entry's own `settled_at` is when a pass last checked the figures against the rows, also while a repository is behind: the time of the total at which the chart over time ends (section 17); an entry a hub from before stored has none, and `counted_at` holds.
    The first save of a setting writes the row, and the migration did for the settings before it; the job `coordinator.next_steps` keeps it.
    After every change of the setting the job `coordinator.saved_settings` writes it at once from the stored state (CONTRIBUTING E-105): a repository with an open pull request keeps its entry, its count by the rule above and its `worked_at`, so `counted_at` stays while one has.
    A core repository without a current count in its entry, for example at the first save of a setting, takes one from `core_repo_worked` when a pass worked out all of it at most 10 minutes back and each of its open pull requests has a row of `core_pull_shown` of its present facts, and none with facts newer than that pass's listing has a row stored since; its `worked_at` is that pass's.
- Table: `core_repo_worked` **(new, #5163)**
  - Columns: `repo_id` PK FK → `core_repo`, `org_id`, `worked_at`; writer grants SELECT, INSERT, UPDATE
  - Notes: when a pass of the job `coordinator.next_steps`, on any hub, last worked out every open pull request of a listed core repository it listed (hub migration `20270101172000_core_repo_worked`); only moved forward.
    `worked_at` is the time of the pass's listing; the pass notes without the lock of the organizations (#5337).
    Read by the job `coordinator.saved_settings` (above).
    Derived (§2.10, class `3c`) and in no export: a restored hub's next pass writes it again.
- Table: `core_pull_figure` **(new, ADR-1516 section 13)**
  - Columns: `id` PK, `org_id`, `wg_id` NULL, `person_id` NULL (only with `wg_id`), `age` (`all`, `24h`, `3d`, `7d`), `kind` (`all`, `feature`, `release`), `name` (`open`, `state`, `next`, `repo`, `no_task`), `key`, `value`, `stored_at`; writer grants SELECT, INSERT, UPDATE
  - Keys: UNIQUE NULLS NOT DISTINCT (`org_id`, `wg_id`, `person_id`, `age`, `kind`, `name`, `key`) (`core_pull_figure_once`)
  - Notes: how many counted rows of `core_pull_shown` a scope holds; `wg_id` null is the whole setting, and `key` the state (also `review`, both states of a review), the next actor or the repository's ID.
    A figure without a row is 0.
- Table: `core_pull_person_figure` **(new, ADR-1516 section 16)**
  - Columns: `id` PK, `org_id`, `reach` uuid, `who`, `age`, `kind`, `name` (those of `core_pull_figure`, `person`, `known`), `key`, `value` (above 0), `stored_at`; writer grants SELECT, INSERT, UPDATE, DELETE
  - Keys: UNIQUE (`org_id`, `reach`, `who`, `age`, `kind`, `name`, `key`) (`core_pull_person_figure_once`)
  - Notes: the figures of `core_pull_figure` per responsible person over several workgroups (hub migration `20261231092500_pull_person_figures`), written in the same transaction (`agent_hub.pulls.persons`).
    `reach` is a value made of the IDs of the workgroups a member reads, of those with a counted pull request; members who read the same ones share it.
    `who` is a person's ID, `none` (no responsible task) or `hidden` (the responsible task lies in a workgroup outside the reach); every counted row belongs to exactly one of them.
    With an empty `who`, `name` is `person` (`key` names one of the three, `value` its open pull requests: a bar of the page) or `known` (1 while the hub counts the reach).
    A figure without a row is 0 while the reach is `known`; without it the reads name no figure.
    A figure that fell to nothing and those of a reach no member has any more are removed.
    After a change of access the job `coordinator.readers`, woken by the signal `log.appended`, counts the table at once.
    Derived (§2.10, class `3c`) and in no export: a restored hub counts it again.
- Table: `pull_life` **(new, ADR-1516 section 17)**
  - Columns: PK (`repo_id`, `number`), `org_id`, `created_at`, `opened` timestamptz[], `closed` timestamptz[], `ended_at` NULL, `task_id` NULL, `stored_at`; writer grants SELECT, INSERT, UPDATE, DELETE
  - Keys: index (`repo_id`, `ended_at`) (`pull_life_ended`)
  - Notes: when a pull request of a counted repository was open (hub migration `20261231104300_pull_course`, as the next three tables): `opened` holds its creation and each reopening, `closed` the end of each of these times, one fewer while it is open.
    Written by the job `pulls.lives` from GitHub and by the job `pulls.course` from the hub's own rows (`agent_hub.pulls.lives`), each only while it holds the organization's advisory lock `pull_course:<org>`, for which no statement waits.
    `repo_id` is a row of `core_repo` or `covered_repo`; `task_id` counts only where the hub keeps no row of the pull request itself.
    The four tables are derived (§2.10, class `3c`) and in no export: a restored hub reads and counts them again.
- Table: `pull_life_repo` **(new, ADR-1516 section 17)**
  - Columns: `repo_id` PK, `org_id`, `read_at` NULL, `due_at`, `counted_at`, `failure` NULL (a code), `failed_at` NULL (only with `failure`), `github_id` NULL, `held_since` NULL; writer grants SELECT, INSERT, UPDATE
  - Notes: when GitHub last answered all pull requests of the repository that changed within 31 days (null while its past is not known), when that is read again, and when the repository last counted.
    `failed_at` is the time of the first read that failed since the last one that did not, and `held_since` the time since which the budget of requests to GitHub holds the read that is due.
    `github_id` is GitHub's ID of the repository the read answered for: once the row of the repository names another one, its past is not known and the next read deletes the former rows of `pull_life`.
- Table: `pull_course` **(new, ADR-1516 section 17)**
  - Columns: `org_id` PK, `repos` uuid, `wgs` uuid[], `reaches` uuid[], `ends_at`, `ready`, `built_at`, `reads` uuid; writer grants SELECT, INSERT, UPDATE
  - Notes: which repositories the lines count (`repos`, a value made of their IDs), for which reaches, and their newest slot; `ready` is false while the past of a counted repository is not known.
    `reads` is a value made of the newest read of each repository: a pass that finds another one counts again.
- Table: `pull_course_line` **(new, ADR-1516 section 17)**
  - Columns: `id` PK, `org_id`, `reach` uuid, `who`, `age` (`all`, `24h`, `3d`, `7d`), `points` integer[] (1,440), `stored_at`; writer grants SELECT, INSERT, UPDATE, DELETE
  - Keys: UNIQUE (`org_id`, `reach`, `who`, `age`) (`pull_course_line_once`)
  - Notes: the open pull requests of one filter at the start of each slot of 30 minutes up to `pull_course.ends_at`, written by the job `pulls.course` (`agent_hub.pulls.course`); `reach` and `who` as in `core_pull_person_figure`.
    A line that is 0 throughout has no row; one nothing counts for any more is deleted.
- Table: `core_pull_open_slot` **(new, ADR-1516 section 13)**
  - Columns: PK (`org_id`, `slot`), `state` (`complete`, `partial`, `missing`), `state_aged` (the same for the figures by age, `absent` for a complete slot from before them); writer grants SELECT, INSERT; append-only (`hub.refuse_change()`)
  - Notes: each slot of the chart, settled once by the job `pulls.open_history` from `core_pull_open_snapshot`, also one without a snapshot.
- Table: `core_pull_open_point` **(new, ADR-1516 section 13)**
  - Columns: `id` PK, `org_id`, `wg_id` NULL, `person_id` NULL (only with `wg_id`; a user, never an agent), `slot`, `open` (above 0), `older_24h`, `older_3d`, `older_7d` NULL; writer grants SELECT, INSERT; append-only (`hub.refuse_change()`)
  - Keys: UNIQUE NULLS NOT DISTINCT (`org_id`, `wg_id`, `person_id`, `slot`) (`core_pull_open_point_once`), FK (`org_id`, `slot`) → `core_pull_open_slot`
  - Notes: the chart's points per scope; a complete slot without a point of the scope is 0.
- Table: `core_pull_open_window` **(new, ADR-1516 section 13)**
  - Columns: PK (`org_id`, `days`, `age`), `first_at`, `latest_at`, `begins`, `ends`, `slots`, `complete`, `gaps`, `absent`, `stale`, `age_since` NULL, `coverage` NULL; writer grants SELECT, INSERT, UPDATE
  - Notes: what the page says beside the chart of a window of 1, 7 or 30 days and an age, written by the job `pulls.open_history` alone when it changed.
    Since migration `20261230120622_covered_pulls` (ADR-4518): `coverage` jsonb NULL (CHECK an array), the entries `{slot, repos}`: the number of counted repositories at the begin of the window and at each slot where it changed; null on a row of the hub before.
- Table: `covered_repo` **(new, [ADR-4518](../adr/4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md))**
  - Columns: `id` PK, `org_id`, `full_name` (`owner/name` in lower case), `github_id` NULL, `private` NULL, `archived`, `default_branch` NULL, `state` (`covered`, `archived`, `not_installed`, `forbidden`, `retired`),
    `read_at` NULL, `read_error` NULL (`not_installed`, `forbidden`), `read_failure` NULL (the code of the newest failed read), `reconciled_at` NULL, `interval_seconds` (60, 300 or 1800), `due_at`, `first_seen_at`.
    The writer has the grants SELECT, INSERT, UPDATE.
  - Keys: UNIQUE (`org_id`, `full_name`) (`covered_repo_name`)
  - Notes: one row per repository of a GitHub owner with an active owner webhook that is no listed core repository (hub migration `20261230120622_covered_pulls`, as the next three tables), written by the jobs `pulls.covered_repos` and `pulls.covered_read` (`agent_hub.pulls.covered`).
    `reconciled_at` is the start of the newest complete reading of its open pull requests, `interval_seconds` and `due_at` its lane and next reading.
    Since migration `20261231013000_covered_follow_up`: `incomplete_since` timestamptz NULL, the start of a reading whose list GitHub answered and that still lacks the first full read of a pull request the hub did not hold; null once a reading is complete.
    While it is set the repository has no current count.
    Since migration `20261231160000_covered_told`: `archive_told_at` timestamptz NULL, when the hub received the newest `repository` delivery of the actions `archived` or `unarchived` it took over for the repository; `archived` holds its word.
    The list of what the installations reach changes `archived` only with an answer GitHub was asked for at least 60 s after that time (`agent_hub.pulls.covered.repos.TOLD_SECONDS`).
    Since migration `20261231233000_covered_name_taken`: `name_taken_at` timestamptz NULL, when the hub learned that another repository has the name, by GitHub's ID; null for a name no other repository took.
    A registration, a link or a review record that names a pull request by this name counts for the row's pull requests only from that time on (`agent_hub.pulls.covered.store.SINCE`).
    None of the four tables references a table of the core repositories, and only a display reads them.
    Since migration `20261231064500_created_pulls` ([ADR-4675](../adr/4675-the-hub-keeps-the-state-of-every-pull-request-the-platform-created.md)): `only_created` boolean, default false.
    It is true for a repository no owner webhook covers, of which the hub keeps only the pull requests the platform created; the job `pulls.covered_created` writes such a row.
    Outside the organization of the hub's own installation the repository of such a pull request is always `not_installed`, because the reader never reads there.
    Since migration `20261231150000_created_pulls_follow_up` its `read_failure` is then `not_configured` while that organization named an installation of its own, for which this hub has no reader.
    Never deleted: a repository that became core, was deleted or renamed, or lost its webhook is `retired`, the last one unless it holds an open pull request the platform created.
    Every change is kept in `row_history` (trigger `covered_repo_history`, E-66), except one of `read_at`, `reconciled_at`, `interval_seconds` or `due_at` alone.
    Exported with its organization.
- Table: `covered_pull` **(new, [ADR-4518](../adr/4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md))**
  - Columns: `id` PK, `org_id`, `repo_id` → `covered_repo`, `number`, `title` (at most 300 characters), `author`, `draft`, `labels` text[], `state` (`open`, `merged`, `closed`), `base`, `head`, `head_sha`, `created_at`, `updated_at`, `merged_at` NULL, `closed_at` NULL,
    `mergeable` NULL (`clean`, `conflict`), `mergeable_current`, `ci` (`success`, `failure`, `pending`, `none`), `rollup` NULL, `comments`, `review1_result` NULL (`no_defect`, `defects`, `invalid`), `review1_head_sha` NULL, `review1_on_head`, the same three for `review2`,
    `merge_ready`, `release`, `responsible_task` NULL (no FK), `changed_at`, `read_at` NULL, `asked_at` NULL, `due_at` NULL.
    The writer has the grants SELECT, INSERT, UPDATE.
  - Keys: UNIQUE (`repo_id`, `number`) (`covered_pull_number`); of the open rows index (`repo_id`, `number`) (`covered_pull_open`), index (`org_id`, `due_at`, `id`) WHERE `due_at` IS NOT NULL (`covered_pull_due`) and index (`repo_id`, `head_sha`) (`covered_pull_head_sha`)
  - Notes: one row per pull request the hub saw open in such a repository, with the columns of `core_pull` the page reads under the same names, written from the deliveries (`agent_hub.pulls.covered.delivery`) and by the job `pulls.covered_read`.
    `read_at` is null until the first full read, `asked_at` is when the hub last asked GitHub for it, and `due_at` when it does so next.
    Since migration `20261231064500_created_pulls` (ADR-4675): `platform` boolean, default false, true for a pull request the platform created; index `covered_pull_platform` (`org_id`, `repo_id`, `number`) of its open rows.
    Since migration `20261231150000_created_pulls_follow_up`: index `covered_pull_reopened` (`org_id`, `closed_at`) of its closed rows, for the reader's question whether one is open again.
    The job `pulls.covered_created` writes such a row before GitHub was asked, with an `updated_at` of 1970, a title that says so and the registered head or 40 zeros.
    `responsible_task` is for display only; no row of `core_pull_task` is written.
    Since migration `20261231160000_covered_told`: `generation` bigint (>= 0, default 0), the turn of the `pull_request` delivery that wrote the row last, 0 while none did.
    A full read writes its answer only while the number is the one it found when GitHub was asked, since `updated_at` does not tell a delivery from an answer of the same second.
    The sequence `covered_turn` (writer USAGE, the same migration) gives the turns: a delivery takes the next one, and a reconciliation takes one before it asks GitHub for a repository's list, so a list never reopens a row a delivery ended after that list was asked for (`agent_hub.pulls.covered.store.write_unread`); it only grows.
    A restore sets it to the highest restored `generation` (`TURNS` in `agent_hub.backup.restore`), so the turns of a restored hub stand above every restored row.
    A writer that finds no row of a pull request holds its place by an advisory lock of the transaction and looks again (`store.found`), so of two first writers the second finds the first one's row and its `generation`.
    A transaction that writes a row of `covered_repo` and rows of its pull requests takes the repository's row first (`store.hold`).
    When GitHub's ID of the repository's name changes, another repository took the name: the rows held under it are ended and get an `updated_at` of 1970 and the `generation` 0 (`store.OTHER`), so the new repository's pull request of the same number is written by its first delivery or read.
    Their checks, merge state and reviews are cleared with it, and so are `platform` and `responsible_task`.
    No text of a comment or a review and no code is stored (E-67).
    Never deleted; every change is kept in `row_history` (trigger `covered_pull_history`, E-66), except one of `responsible_task`, `changed_at`, `read_at`, `asked_at` or `due_at` alone.
    Exported with its organization.
- Table: `covered_pull_shown` **(new, [ADR-4518](../adr/4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md))**
  - Columns: `pull_id` PK → `covered_pull`, and the other columns of `core_pull_shown`; writer grants SELECT, INSERT, UPDATE
  - Keys: index (`org_id`, `created_at` DESC, `pull_id` DESC) WHERE `counted` (`covered_pull_shown_counted`)
  - Notes: what the lists show of these pull requests, written by the job `coordinator.next_steps` as `core_pull_shown`; the next step is `not_core`, and `not_read_yet`, `read_throttled` or `read_failed` for one the platform created while its row is not GitHub's present answer (ADR-4675).
    `merge_hold` is always null, since the hub decides no merge there.
    `core_pull_figure` counts the counted rows of both tables, and `core_pull_counted` marks such a repository with `covered`, one kept for the platform's own pull requests alone also with `only_created`.
    Derived (§2.10, class `3c`) and in no export: a restored hub works it out again.
- Table: `covered_cursor` **(new, [ADR-4518](../adr/4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md))**
  - Columns: `org_id` PK, `seq` bigint (>= 0); writer grants SELECT, INSERT, UPDATE
  - Notes: up to which `github_delivery_raw.seq` the job `pulls.covered_repos` took over the names of repositories (§2.10, class `cursor`); in no export, so a restored hub begins at its first delivery.
    Since migration `20261231013000_covered_follow_up` the row also holds what that job worked out of the repositories outside the figures of the page.
    `unreadable_total` and `pending_total` (integer, >= 0, default 0) are the numbers of all of them.
    `unreadable` and `pending` (jsonb arrays of `{name, reason}`, default empty) are the first ones by name, at most as many as the contracts of `open-counts` and `states` allow.
    A request only reads these four values (ADR-1191); a restored hub works them out again with the job's next pass.
- Table: `core_pull_overview` **(new, ADR-1516)**
  - Columns: `org_id` PK (no FK), `repos` text[] (the ordered `owner/name` as an admin wrote them, at most 50), `set_by`, `set_at`, `size` integer (>= 0, the number of entries of `repos`), `unsettled` jsonb (one entry per name of `repos`); writer grants SELECT, INSERT, UPDATE; history trigger `core_pull_overview_history`
    Two further triggers set the derived columns, each before every insert and update and enabled always: `core_pull_overview_size` and `core_pull_overview_unsettled`.
  - Notes: an organization's setting of the open pull request overview (hub migration `20261217195912_pull_overview`): no default row, written by `PUT /v1/orgs/{org}/pull-overview`; an admin's change overwrites the row and `hub.keep_row()` keeps the old one (E-66).
    `size` is set by its trigger in the statement that writes `repos`, whichever code writes it (hub migration `20261231082400_pull_overview_size`, which filled it for the existing rows without a version in `hub.row_history`).
    The reads of the page "Pull Requests" answer it as the setting's size and `uncounted` until the organization's row of `core_pull_counted` exists, and count nothing (KONZEPT E-101).
    `unsettled` is set the same way by its trigger (hub migration `20270101235000_pull_overview_unsettled`, which filled it for the existing rows without a version in `hub.row_history`).
    It holds the entry of each name (`[{name, id, current, worked_at, uncounted}]`, in the order of `repos`) as `core_pull_counted.repos` holds it before a pass settled the setting.
    Each is not counted (`id` and `worked_at` null, `current` false) and marked as without a current count (`uncounted` true).
    Those reads answer these stored entries until the organization's row of `core_pull_counted` exists, so `show=uncounted` of `open-counts` marks no repository at the request.
- Table: `core_merge_rule` **(new, ADR-1153, amendment of 2026-12-26)**
  - Columns: PK (`org_id`, `repo`, `base`) (no FK; `repo` the `owner/name` in lower case, `base` never `staging`), `merge_after` (`review1`, `both`; `release_gate` for `main` alone), `pulls` (`all`, `admins`; `admins` only with `review1`), `set_by` NULL (null: a migration), `set_at`, `repair_ignores`, `verified_rows`, `database_notice` (each default false)
    The writer has the grants SELECT, INSERT, UPDATE; the history trigger is `core_merge_rule_history`.
  - Notes: when the hub merges a finished pull request of a repository into a base (hub migration `20261227090552_core_merge_rule`); no row means the same as `both`.
    Which reviews `review1` and `both` ask for is in `docs/a38.md`, "Which reviews Ready and a merge need".
    `release_gate` (hub migration `20261227185500_core_merge_rule_release_gate`): a release into `main` only once the status `release gate` passed on its head; `main` takes no `review1`.
    Hub migration `20261227235950_release_gates_of_the_constant` writes it for `main` of agent, app and wallet-api, which a constant of the hub named before.
    `repair_ignores` (hub migration `20261227201500_merge_rule_ignores`): an ignored test run names its repair or overrun (ADR-3374), never for `main`.
    `verified_rows` (hub migration `20261228083000_merge_rule_verified_rows`): every head of the repository, whatever its base, owes the verified verdict on its heavy test rows (ADR-3478), never set for `main`; the migration sets it for `develop` of `dfxswiss/agent`, which a constant of the hub named before.
    `database_notice` (hub migration `20261228201500_merge_rule_database_notice`, which seeds `develop` of the one repository whose workflow the judgement implements): the hub judges the database change notice of a pull request into that base itself (ADR-3826, amendment of 2026-12-28), never for `main`.
    A rule with it, of any base, has every deciding statement refuse kept facts of the repository without the current mark of the judged evidence, read as the rule is at the decision (`mergerules.NOTICE_OWED`, ADR-3826, second amendment of 2026-12-29).
    Written by `PUT /v1/orgs/{org}/merge-rules`; an admin's change overwrites the row and `hub.keep_row()` keeps the old one (E-66).
- Table: `core_pull_merge_release` **(new, ADR-1153, amendment of 2026-12-30)**
  - Columns: PK (`repo_id`, `number`) (no FK; `number` above 0), `org_id`, `released` boolean, `set_by`, `set_at`, all NOT NULL; `pull_node_id` NULL (1 to 128 bytes) (hub migration `20270101234500_merge_release_identity`); writer grants SELECT, INSERT, UPDATE; history trigger `core_pull_merge_release_history`
  - Notes: whether an admin released this one pull request to merge after a clean Review 1 (hub migration `20261230231200_merge_release`); no row and `released` false both leave the word to the next level.
    `pull_node_id` names the pull request it was given to, by GitHub's node ID as `core_pull` held it at the save, which is refused without one.
    The release holds only while the present pull request of the number has that ID (`mergerules.released_to`); a row without it releases nothing.
    Written by `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release`; a change overwrites the row and `hub.keep_row()` keeps the old one (E-66).
- Table: `task_merge_release` **(new, ADR-1153, amendment of 2026-12-30)**
  - Columns: `task_id` PK (no FK), `org_id`, `released` boolean, `set_by`, `set_at`, all NOT NULL; writer grants SELECT, INSERT, UPDATE; history trigger `task_merge_release_history`
  - Notes: the same for one task and every pull request it created or adopted by an operation (`core_pull_task`, `source` `operation`), read with each decision (`mergerules.FACT`; migration `20261230231200_merge_release`).
    An operation counts only when its `pull_id` is the `github_id` of the present pull request; without either ID it releases nothing (`mergerules.TASK_RELEASE`).
    Written by `PUT /v1/tasks/{task}/merge-release`, kept like the row above.
- Table: `core_pull_merge_after` **(new, ADR-1153, amendment of 2026-12-30)**
  - Columns: `pull_id` PK → `core_pull`, `org_id`, `level` NULL (`pull`, `task` or `org`; null: the hub waits for both reviews), `releasable` boolean, `release` jsonb NULL (`{level, set_by, set_at}` of the release that holds, of a task with its `task_id` and `wg_id`), `stored_at`; writer grants SELECT, INSERT, UPDATE
  - Notes: what the page of the pull request shows of the two tables above and the setting ([KONZEPT E-101](../KONZEPT.md#e-101); hub migration `20261231233800_merge_after_stored`).
    Written when it changed (`mergereleases.store`): by the save of a pull request's own release for that one, by the job `automerge.merge_after` at once after every other event that concerns it, and by the job `coordinator.next_steps` for every open one as the safety net.
    No decision reads it; a pull request without a row shows as one that takes no release.
- Table: `org_release_branches` **(new, ADR-3800, amendment of 2026-12-29)**
  - Columns: `org_id` PK (no FK), `branches` text[] (at most 10 names in lower case, default `main`, `master`, `staging`), `set_by` NULL (null: the row the organization started with), `set_at`; writer grants SELECT, INSERT, UPDATE; history trigger `org_release_branches_history`
  - Notes: the release branches of an organization, whose workflow runs a session never re-runs outside the pull requests of its own task (check H4d; hub migration `20261229000500_org_release_branches`, which writes the default for every organization, as the genesis does for a new one).
    Without a row every branch counts as one.
    Written by `PUT /v1/orgs/{org}/release-branches`; an admin's change overwrites the row and `hub.keep_row()` keeps the old one (E-66).
- Table: `core_pull_open_snapshot` **(new, ADR-1516 section 8)**
  - Columns: `id` PK, `org_id` (no FK), `slot` (the start of its 30 minutes), `at`, `repos` text[] (the setting at that time), `total` NULL, `uncounted`, `complete`, `unattributed` NULL (set exactly for a complete row); writer grants SELECT, INSERT; append-only (`hub.refuse_change()`)
  - Keys: UNIQUE (`org_id`, `slot`)
  - Notes: the open pull requests of the setting at one slot, written by the job `pulls.open_history` (hub migration `20261219191842_core_pull_open_history`).
    The job counts them itself from `core_pull`, with the workgroup and person of their responsible tasks and their ages, in one transaction of REPEATABLE READ, and never copies the stored figures (`core_pull_figure`).
- Table: `core_pull_open_person` **(new, ADR-1516 section 8)**
  - Columns: `snapshot_id` → `core_pull_open_snapshot`, `org_id`, `slot`, `person_id`, `wg_id` (no FK), `open` (above 0); PK (`snapshot_id`, `person_id`, `wg_id`); writer grants SELECT, INSERT; append-only (`hub.refuse_change()`)
  - Keys: index (`org_id`, `person_id`, `slot`) INCLUDE (`wg_id`, `open`)
  - Notes: of a complete snapshot only, the open pull requests per person and workgroup of their responsible task at that time (ADR-1137 section 6: the task's `assignee_id`, else its owner); with `unattributed` they add up to `total`.
- Table: `core_pull_stage` **(new, TASK-GLANCE)**
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `number`, `branch`, `state` (`reached`, `outstanding`, `unknown`), `via` NULL (`ancestor`, `release_pull`; set exactly for `reached`), `reached_at` NULL (set exactly for `reached`),
    `reason` NULL (`compare_failed`, `merge_commit_unknown`, `history_rewritten`, `carrier_unknown`, `not_installed`, `forbidden`; set exactly for `unknown`), `release_number` NULL (set for `release_pull`), `merge_sha` NULL, `carrier_sha` NULL (set exactly for `reached`), `branch_sha` NULL, `checked_at`
  - Keys: UNIQUE (`repo_id`, `number`, `branch`), index (`checked_at`) WHERE `state` <> `reached`
    Index (`repo_id`, `branch`, `number`) WHERE `state` = `outstanding` (`core_pull_stage_outstanding`, what a release pull request contains, migration `20261224090000_release_todos_due`).
  - Notes: whether the change of a merged core pull request is contained in a later branch of its repository's release flow, as the job `glance.stages` checked it at GitHub (contracts/changes/TASK-GLANCE.md); every overwrite is kept by `hub.keep_row()` (bump columns `checked_at`, `branch_sha`).
- Table: `core_pull_revert` [AO] **(new, TASK-GLANCE)**
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `number`, `by_number` (not `number`), `found_at`
  - Keys: UNIQUE (`repo_id`, `number`, `by_number`), index (`repo_id`, `by_number`)
  - Notes: a merged core pull request and the merged pull request whose title is GitHub's revert title of it (`Revert "<title>"`), merged after it into the same base; append-only (`hub.refuse_change()`, E-66).
- Table: `release_todos_due` **(new, [pull request records](../pull-request-records.md), section "Releases")**
  - Columns: `repo_id` PK → `core_repo`, `org_id`, `requested_at`, `counted_at` NULL, `requests` bigint DEFAULT 0 (migration `20261224090001_release_todos_due_requests`); writer grants SELECT, INSERT, UPDATE (no DELETE)
  - Keys: index (`requested_at`) WHERE `counted_at` IS NULL (`release_todos_due_open`)
  - Notes: since migration `20261224090000_release_todos_due`: the open request of the count of the open to-dos a repository's release pull requests contain (`core_pull.contained_open_todos`), one row per repository, written only while the switch `task_todos` is on.
    A writer queues its repository with one upsert after its last write of a task, a pull request or a link (a new request time, `requests` one higher, `counted_at` NULL): a change of a task's count of open to-dos, a stage row that is new or whose state changed, a new task link of a merged pull request, and a release pull request that is new or whose state, base or head changed.
    The job `records.contained` reads the open rows with their `requests`, the oldest `requested_at` first, counts each repository in a short transaction of its own under a transaction-level advisory lock of the repository, and sets `counted_at` only while `requests` is still the one it read.
    So a request during the count stays open, also one with the same request time as the one read; `requested_at` only orders the open rows, and an existing row keeps its state without a backfill.
    Never deleted; overwritten by every request, the count itself is in `core_pull`, whose changes `hub.keep_row()` keeps (E-66 class 3c); exported with its organization.
- Table: `merge_obligation` [AO] **(new, ADR-1153)**
  - Columns: `id` PK, `org_id`, `wg_id`, `task_id`, `epoch` NULL and `tag` NULL (the link of `pr_link`, both or neither), `repo_id` NULL → `core_repo` and `number` NULL (the core pull request, both or neither; at least one of link and core pull request), `opened_at`
  - Keys: UNIQUE (`wg_id`, `epoch`, `tag`), UNIQUE (`repo_id`, `number`), index (`task_id`)
  - Notes: one per merged pull request of a task whose A38 reviews at the merged head were not complete and clean (hub migration `20261214132141_merge_obligation`), opened from a device's report (`POST /v1/device/pr-outcomes`) or by the job `pulls.merge_obligations` from `core_pull`; one merge has one row; append-only (`hub.refuse_change()`, E-66).
- Table: `merge_obligation_step` [AO] **(new, ADR-1153)**
  - Columns: `obligation_id` (no foreign key), `seq`, `at`, `kind` (`facts`, `linked`, `instructed`, `fixed`, `met`), `source` NULL (`device`, `hub`; exactly for `facts`), `review1` NULL and `review2` NULL (exactly for `facts`), `epoch` NULL and `tag` NULL (the link of `linked` or of a `fixed` link), `number` NULL (the core pull request of a `fixed` one)
  - Keys: PK (`obligation_id`, `seq`), index (`epoch`, `tag`) WHERE `kind` = `linked`
  - Notes: every change of a merge obligation in order: new review facts of a source, the link a device's report joined, the instruction handed, the fix pull request, the close; its state is derived from them (`agent_hub.tasks.obligations`); append-only (`hub.refuse_change()`, E-66).
- Table: `merge_obligation_open` **(new, ADR-1191)**
  - Columns: `obligation_id` (no foreign key), `wg_id`, `epoch`, `tag` (a link of `pr_link`)
  - Keys: PK (`obligation_id`, `epoch`, `tag`), index (`wg_id`, `epoch`, `tag`)
  - Notes: the links of every obligation that is not `met`, its own and the attached ones (hub migration `20261226171500_merge_obligation_open`), written only by the insert triggers of `merge_obligation` and `merge_obligation_step`, which remove them with the step `met`.
    `GET /v1/workgroups/{wg}/pr-links?state=obligation` reads its links by it, so no request reads the ended obligations.
    Derived (E-66 class 3c): no export carries it, a restore fills it again from the restored rows.
- Table: `merge_review` [AO] **(new, ADR-1153)**
  - Columns: `wg_id`, `epoch`, `tag` (the link of `pr_link`), `seq`, `at`, `review1` NULL and `review2` NULL (both or neither; `none` for a base without A38 reviews)
  - Keys: PK (`wg_id`, `epoch`, `tag`, `seq`)
  - Notes: the review facts a device reported with a merged link: a first row without words while it has read none (the link waits for its facts and keeps its task open, `agent_hub.tasks.obligations.waits_for_facts`), then every change of the read words; append-only (`hub.refuse_change()`, E-66).
    The hub writes the first row when it books a merge itself, a device's first report when that books it.
    A device's report of a merge booked before adds a second row, without words while nothing was read and whatever its time (`confirmed`), so every row after the first is a device's.
- Table: `moved_target_event` [AO] **(new, ADR-1316 P9b)**
  - Columns: `id` PK, `case_id` (the `found` row's `id`), `org_id`, `wg_id`, `task_id`, `session_id`, `event` (`found`, `final`, `ordered`, `delivered`), `rule` NULL, `turn_at` NULL and `turn_seq` NULL (exactly for `found`: the rule's version and the end of the turn the guest matched -
    the session's `idle` or `suspended` transition the hub held when the report came, its device time and its `seq`, by which the hub orders turns),
    `reason` NULL (exactly for `final`), `answers` NULL (`ordered`, `final`), `heads` jsonb NULL (exactly for `ordered`: per open pull request its `core_pull.id`), `device_id` NULL (exactly for `delivered`), `at`
  - Keys: UNIQUE (`case_id`) WHERE `event` IN (`final`, `ordered`), UNIQUE (`case_id`) WHERE `event` = `delivered`, index (`at`, `id`) WHERE `event` = `found`, index (`session_id`, `at` DESC) WHERE `event` = `ordered` OR (`event` = `final` AND `reason` = `exhausted`)
  - Notes: the cases of the moved-target check (hub migration `20261221212136_moved_target_event`, `agent_hub.movedtarget`, ADR-497): a main session's guest matched the final text of a turn against the hub's rule (`session.target_moved`), the hub's decision and the delivery of its answer; never the text; append-only (`hub.refuse_change()`, E-66).
- Table: `early_stop_event` [AO] **(new, #2194)**
  - Columns: `id` PK, `case_id` (the `found` row's `id`), `org_id`, `wg_id`, `task_id`, `session_id`, `event` (`found`, `final`, `ordered`, `delivered`), `rule` NULL, `cause` NULL (`question`, `announced`, `open`), `turn_at` NULL and `turn_seq` NULL (exactly for `found`: the rule's version, the kind
    of the early stop and the end of the turn - the session's `idle` transition of exactly the turn end the report names by its device time, that time and its `seq`),
    `reason` NULL (exactly for `final`), `answers` NULL (`ordered`: the continuations since the last instruction of a person with this one; `final` `limit` and `no_progress`: those counted), `device_id` NULL (exactly for `found` - the device whose runner reported the case, the only one its continuation is listed to - and `delivered`), `at`
  - Keys: UNIQUE (`case_id`) WHERE `event` IN (`final`, `ordered`), UNIQUE (`case_id`) WHERE `event` = `delivered`, UNIQUE (`session_id`, `turn_seq`) WHERE `event` = `found` (one case per turn end), index (`at`, `id`) WHERE `event` = `found`, index (`session_id`, `at` DESC) WHERE `event` = `ordered`
  - Notes: the cases of the early-stop check (hub migration `20261223084500_early_stop_event`, `agent_hub.earlystop`, contracts/changes/EARLY-STOP.md): a main session's guest found an early stop in the final text of a turn (`session.stopped_early`), the hub's decision and the delivery of its continuation; never the text; append-only (`hub.refuse_change()`, E-66).
  - Notes: `turn` bigint NULL CHECK >= 1 and NULL for every event but `found` (hub migration `20261223165531_early_stop_turn`, #2310, contracts/changes/EARLY-STOP-TURN.md): the runner's turn number of the reported turn end (`runner.session_turn`), which the notice lists and the runner compares under its delivery lock; NULL for a report of an older runner.
    A report whose device time matches two `idle` transitions of the session is recorded as no case (fail closed).
- Table: `model_wake` [AO] **(new, ADR-4686)**
  - Columns: `id` PK, `wake_id` (`id` of the `planned` row, for `exhausted` its own), `org_id`, `wg_id`, `task_id`, `session_id`, `stop_seq` (the `seq` of the session's `idle` transition the provider's refusal ended), `event` (`planned`, `delivered`, `exhausted`), `reason` (the reason of that transition),
    `attempt` and `first_at` NULL (exactly for `delivered`: the place in the chain of refusals and its start), `due_at` NULL (all but `planned`), `device_id` NULL (all but `delivered`), `at`
  - Keys: UNIQUE (`session_id`, `stop_seq`) WHERE `event` IN (`planned`, `exhausted`), UNIQUE (`wake_id`) WHERE `event` = `delivered`, index (`due_at`) WHERE `event` = `planned`
  - Notes: the hub's own continuations of a main session the model provider refused and no runner continues (hub migration `20261231081500_model_wake`, `agent_hub.sessions.model_wake`); append-only (`hub.refuse_change()`, E-66).
- Table: `task_supervision` [AO] **(new, ADR-1490)**
  - Columns: `id` PK, `org_id`, `task_id`, `session_id`, `event` (`woken`, `delivered`, `escalated`, `cleared`, `resolved`; `resolved` hub migration `20261217214854_core_repo_reconciled`), `key` (SHA-256 of the unfinished heads), `person_at` NULL (the newest input of a person the case is under),
    `heads` jsonb array (per core pull request its `core_pull.id`, head commit and review results; in a row about open to-dos (ADR-4681) per to-do `{todo}`, its ID, and `key` is then the SHA-256 of the open to-dos and the number of ended pull requests), `wake_id` NULL (exactly for `delivered`), `reason` NULL (`no_progress`, `undelivered`, `limit`; exactly for `escalated`), `at`
  - Keys: index (`task_id`, `at`, `id`), UNIQUE (`wake_id`) WHERE `event` = `delivered`, index (`at`, `id`) WHERE `event` = `woken`
  - Notes: the hub's supervision of unfinished pull request work of a task (hub migration `20261217164326_task_supervision`, `agent_hub.supervision`): its wakes of the task's main session, their delivery, the end of a wake whose case resolved, the escalation to people and its clearing; the state of a task is its newest rows; append-only (`hub.refuse_change()`, E-66).
- Table: `telegram_bot_use`
  - Columns: `id` PK (the row's own ID), `credential_id` (the record's ID, no foreign key; UNIQUE among the rows without `removed_at`: partial index `telegram_bot_use_credential_id_key`), `owner_id` (UNIQUE among the rows without `removed_at`: partial index `telegram_bot_use_owner_id_key`), `bot_id` bigint (UNIQUE among the claimed rows without `removed_at`:
    partial index `telegram_bot_use_bot_id_key`), `state` CHECK in (`unchecked`,`ok`,`token_revoked`,`conflict`,`unreachable`,`mismatch`), `refused`, `blocked` (counters), `state_at`, `device_id` NULL, `claimed`, `removed_at` NULL (CHECK `telegram_bot_use_removed_unclaimed`: a removed row is never claimed); the writer holds no DELETE right
  - Notes: the plaintext mirror of a user's `telegram_bot` record (ADR-706, hub migration `0099_telegram_bot`): `bot_id` (the token's numeric prefix) sent by the owner's client with the record, so one bot serves one user only once its claim holds: `claimed` is set by the serving device's report `ok` (its `getMe` named the bot with the owner's token;
    the device of an ended newest main session takes no new claim, a held claim stays) and cleared by `token_revoked` or `mismatch` (a report `ok` naming another bot is stored as `mismatch`), and a `bot_id` another user claims is `409 id_conflict` (`bot_in_use`); a device's write of the record keeps it;
    the state and counters as the device of the newest main session with a device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed) reports them (`PUT /v1/device/telegram/{owner}`, `ok` with the `bot_id` its `getMe` confirmed, which must be the stored one);
    a new version of the record with the same bot written through `PUT /v1/me/credentials/telegram_bot` or the device write of a link sets the state `unchecked` again (with `state_at`, audited as `telegram.status`), while a `CK` rotation (`records.rotate`) keeps the token and the state;
    the state and counters of the row not removed follow each report (a report naming another bot stores the state `mismatch` and keeps the counters and the `device_id` of the device that counted them; its audit row carries the counters it reported, `reported_refused`, `reported_blocked`), each change of the state, the claim, the reporting device or the counters audited as `telegram.status`;
    `refused` and `blocked` (0 to `COUNTER_MAX` = 2³¹−1); each change of the counters is audited as well, and every report that replaces the counters or the reporting device names the device and the counters the row held before (`previous_device_id`, `previous_refused`, `previous_blocked`), so every value the counters had at the hub stays in the audit (E-66);
    the device sends higher counters alone at most once per 300 s (`agent_runner.telegram.forms.COUNTER_WINDOW_S`); a report of any state checked with another record or another version than `credential.version` of the row's record is refused (`409 version_conflict`, `record_outdated`);
    in `storage/bounds.py` the table is of the kind `entity` (a row for each record and bot a user stored, never removed; not `record`, as the row not removed is updated by the status reports); the hub never deletes a row and never overwrites a row's bot (a choice of this design, not a demand of E-66): deleting the record sets `removed_at` and clears `claimed` (`credentials.records.delete_record`;
    also when a released orphaned registration takes the user's records, `auth.jobs`, `telegram.store.remove_owner`; the credential row itself goes by the existing delete), another `bot_id` or a removed record's ID written again marks the old row `removed_at` and unclaimed with the state it had and inserts a new row, every read and write sees the rows without `removed_at` only;
    never the token, an account, a chat or a text
- Table: `device_request`
  - Columns: `id` PK, `user_id`, `device_id`, `kind` CHECK in (`github.connect`,`claude.login`,`credential.check`,`mailbox.check`,`github.pull_status`, later `vnc.open`, `mac.restore`, `process.profile` and `terminal.attach` of migration `0077_terminal_attach`, ADR-544, `telegram.link` of migration `0099_telegram_bot`, ADR-706,
    `model.check` and `model.login` of migration `20261212104023_central_credential`, ADR-1027, `program.login` of migration `20261214065326_second_program_credentials`, `github.release_review` of migration `20261224102037_release_review`, ADR-1821 section 7, `github.person_act` of migration `20261228123000_person_acts`, ADR-3726,
    and `browser.operate` of migration `20270101185200_browser_operate`, ADR-5285),
    `state` CHECK in (`pending`,`delivered`,`answered`,`failed`,`expired`), `envelope` text, `org_id` NULL (a `github.connect` for a company account, KOR-47), `slot` NULL (the root's subject, KOR-73, migration `0041_request_slot`: replacement only within one slot), `created_at`, `expires_at` (+15 min; +12 hours for `terminal.attach`; +10 min for `telegram.link`)
  - Notes: `credential_id` NULL (migration `20261223200001_transfer_login_replay_order`, ADR-1882 amendment): the record the first stored write of a `program.login` request named, written by the hub of #2325 and the previous hub code.
    Since migration `20261224005232_request_binding` the hub binds in `request_binding` and still honours this column, which stays for the roll-out and a rollback (`requests.store.bind_record`); it is legacy: still read, written only by the previous hub code.
    The trigger `device_request_binding_kept` (migration `20261224012514_request_binding_kept`) refuses a statement that sets the column of a request bound in `request_binding` to another record (`check_violation`), so after a rollback the previous hub code's repeat naming another record rolls back as a whole.
  - Notes: the partial index `device_request_program_login_open` on (`coalesce(org_id, user_id)`) WHERE `kind = 'program.login'` AND `state IN ('pending','delivered')` (migration `20261223233051_transfer_login_open_any`, which drops the index `device_request_program_login_unbound` of the unbound ones) holds the active login requests, bound or not, which hold a move of their owner's login up.
- Table: `release_review` (ADR-1821 section 7, migration `20261224102037_release_review`)
  - Columns: `release_id` PK → `release_request`, `org_id`, `wg_id`, `request_id` UNIQUE (the `device_request` of kind `github.release_review`), `merge_request_id` UNIQUE, `person_id`, `device_id`,
    `outcome` NULL CHECK in (`given`,`review_not_connected`,`review_no_access`,`review_refused`,`review_stale`,`review_invalid`,`review_unreachable`,`review_facts_missing`), `outcome_at` NULL (set with it), `written_at` NULL (the last write the hub let the central executor make), `writes` smallint (how many it let happen for the present request, at most 3), `created_at`
  - Notes: the GitHub approval the ordering release approval released; `device_id` is the central executor it was released to; the outcome is set once, a request that ended without one keeps it NULL; never deleted (E-66).
    An approval given again after a merge request refused for a reason ADR-1821 section 7 names (the GitHub approval missing, `assessment_failed` or `checks_not_green`) replaces the row's request, merge request, person, device and outcome, sets `writes` to 0 and keeps `written_at`; `row_history` keeps the earlier ones.
- Table: `person_act` (ADR-3726, migration `20261228123000_person_acts`)
  - Columns: `id` PK, `request_id` uuid UNIQUE NULL (the `device_request` of kind `github.person_act`; null exactly for `rollout`), `org_id`, `person_id`, `account_id` bigint NULL (the GitHub account the act is judged for),
    `act` (`merge`, `ready`, `approve`, `close`, `reopen`, `rerun`, `dispatch`, `rollout`), `repo` text (`owner/name` in lower case), `number`, `base`, `head_sha` (the pinned pull request, null for `rerun` and `dispatch`),
    `method` (`merge`, `squash`, `rebase`; exactly for `merge`), `node_id` text NULL (the pull request's GraphQL ID; the draft to mark ready must be the one the person signed), `run_id` bigint (exactly for `rerun`), `failed_only` boolean NULL (only `true`, only for `rerun`), `workflow` and `branch` (exactly for `dispatch`),
    `passed_over` text[] (at most 80: every condition the person confirmed to pass over), `passed_over_total` (their number, kept by the trigger `person_act_passed_over_total`, KONZEPT E-101, migration `20261229050500_condition_totals`), `role` (`none`, `read`, `triage`, `write`, `maintain`, `admin`) and `role_read_at` (both or neither; null only for a `rollout` or a `rerun`),
    `release_id` NULL → `release_request`, `created_at`, `written_at` NULL (the one permission to write), `outcome` NULL (`done`, `act_not_connected`, `act_no_access`, `act_refused`, `act_stale`, `act_invalid`, `act_unclear`, `act_unanswered`) and `outcome_at` (both or neither), `state` (`waiting`, `done`, `failed`; as the page shows it, migration `20261228164000_person_offers`);
    index (`org_id`, `repo`, `number`, `created_at` DESC, `id` DESC); index (`created_at`) where `state` is `waiting`
  - Notes: one act of a person on GitHub through that person's own account (`agent_hub.personacts.store`), or the approval of a release that was merged on GitHub (`rollout`, which writes nothing there).
    A request that has a `written_at` gets no second permission; the outcome is set once, for a `rollout` with its order; never deleted (E-66), every update kept in `row_history`
- Table: `github_account` (ADR-3726, migration `20261228123000_person_acts`; ADR-3819, migration `20261228231500_person_proof_record`)
  - Columns: `user_id` PK, `account_id` bigint, `named_at`, `confirmed_at` timestamptz NULL, `proof_account` bigint NULL, `proof_record` uuid NULL and `proof_sig` bytea NULL (all or none),
    `proven_account` bigint NULL (dead: the trigger `github_account_proof` keeps it null, whoever writes); index (`account_id`)
  - Notes: the GitHub account of a person: named by the person's own client from the sealed `github` record, and confirmed by the central executor, which opens that record before a write (`agent_hub.personacts.rights`).
    A name proves nothing and decides only what the page offers; another account named later clears `confirmed_at`; every update kept in `row_history`.
    `proof_account` (ADR-3819) is the account GitHub named for the person's token to the central executor, `proof_record` the ID and `proof_sig` the signature of the record that token came from;
    the proof counts only while `proof_account` equals `account_id` and the person's primary `github` record in `credential` has exactly this ID and signature.
    Every write of that record clears the proof in its own commit (triggers `credential_ends_proof_*` on `credential`), and so does another account (trigger `github_account_proof`)
- Table: `github_right` (ADR-3726, migration `20261228123000_person_acts`)
  - Columns: (`repo_id` → `core_repo`, `account_id`) PK, `org_id`, `role` (as in `person_act`), `read_at` (a bump column of its row history), `expired_at` NULL (since when the right is too old to be shown, set by the job `personacts.settle`; migration `20261228164000_person_offers`)
  - Notes: the right GitHub gives a named account in a coordinated repository, read by the job `personacts.rights` every two minutes; it counts for 15 minutes after its read (`rights.MAX_AGE`), and an account GitHub does not list has the role `none`
- Table: `rules_release` (ADR-4767, migrations `20261231140500_rules_release` and `20270102001500_rules_release_org_admin`)
  - Columns: `id` PK, `org_id`, `repo_id` → `core_repo`, `number`, `head_sha` text (40 or 64 hex), `person_id`, `account_id` bigint NULL (the person's GitHub account), `role_read_at` NULL (when the hub read that account's right `admin` in the repository),
    `agent_id` NULL and `session_id` NULL (who passed the release on; both null for the person's own browser), `released_at`;
    `account_id` and `role_read_at` are both null exactly for a release that rests on the role in the organization;
    UNIQUE (`repo_id`, `number`, `head_sha`, `account_id`, `person_id`), and UNIQUE (`repo_id`, `number`, `head_sha`, `person_id`) where `account_id` is null
  - Notes: an admin of the organization the repository belongs to, or of the repository on GitHub, released exactly one pull request that changes rules documents alone, at exactly one head (`agent_hub.personacts.rules`).
    It counts only for that repository, number and head, and only while the role it rests on holds (`agent_hub.automerge.rulesrelease`).
    With an account that is a live right `admin` of it in the repository (`github_right`).
    Without one the person is an active admin of the repository's organization (`org_member`) whose installation reaches the repository (`installation_reach`).
    A new head needs a new row.
    A row is never changed or deleted
- Table: `person_pull` (ADR-3819, migration `20261228191500_person_acts_any_repository`)
  - Columns: (`person_id`, `org_id`, `repo`, `number`) PK, `asked_at`, `read_at` NULL (both bump columns of its row history), `outcome` NULL (`read`, `unread`, `unknown`), `account_id` bigint NULL and `role` NULL (as in `person_act`; the account the read judged),
    `state`, `draft`, `base`, `head`, `head_sha`, `node_id`, `conflict`, `word` (GitHub's `mergeable_state`), `author_id`, `methods` (the merge methods the repository's settings allow), `ruled` (those of them a rule of the base excludes, migration `20261228231500_person_proof_record`) and `method` (the proposed one), null unless the outcome is `read`,
    `waiting`, `stale`, `frozen` and `acts` jsonb (the state the page shows, as the job judged it); partial indexes of the rows that wait for a read and of those that count
  - Notes: a pull request of a repository the hub does not keep, as the hub last read it for the person who named it (`agent_hub.personacts.outside`, job `personacts.pulls`).
    Read and shown only for the person's proven account; only that person's acts are judged from it, and never one in a kept repository; never deleted (E-66), every update kept in `row_history`
- Table: `core_pull_acts` (ADR-3726, migration `20261228164000_person_offers`)
  - Columns: `pull_id` PK → `core_pull`, `org_id`, `state`, `head_sha` (the head the answer is for; one for another head is not shown), `author_id` bigint NULL, `acts` jsonb, `changed_at`; index (`pull_id`) where `state` is `open`
  - Notes: what each act on a pull request takes, worked out outside the request (`agent_hub.personacts.offers`, [KONZEPT E-101](../KONZEPT.md#e-101)): its conditions and one refusal per kind of person, which is the role GitHub gives the account, also as the author, or why no right is known.
    The page selects the refusal of the asking person's kind; an order and the write are judged from the tables themselves.
    Derived, written only when it changed, in no backup and without a row history
- Table: `release_own` (ADR-3726, migration `20261228164000_person_offers`)
  - Columns: (`wg_id`, `number`) PK, `org_id`, `offer` jsonb, `changed_at`, `conditions_total` (how many `conditions` the offer holds, kept by the trigger `release_own_conditions_total`, migration `20261229050500_condition_totals`)
  - Notes: the same, with its `head` in `offer`, for a release pull request of DFXswiss/agent in a workgroup with a live deploy target: `own` of the release overview, also for a confirmed account and for a person with a merge grant of `main`
- Table: `release_approval_again` (ADR-1821 section 7, migration `20261224102037_release_review`)
  - Columns: `id` PK, `release_id` → `release_request`, `org_id`, `wg_id`, `person_id`, `credential_id` bytea, `fingerprint`, `signature`, `at`
  - Notes: append-only; the gesture of an approval given again with a key that approved the release before; it counts nothing and only answers a retry whose reply was lost.
- Table: `release_gesture` (ADR-1821 section 7, migration `20261230080000_release_gesture`)
  - Columns: (`fingerprint`, `gesture` bytea of 32 bytes) PK, `approval_id` UNIQUE (its row of `release_approval` or `release_approval_again`), `org_id`, `wg_id`, `at`, `parsed` boolean (default true); index (`fingerprint`) of the rows not parsed (`release_gesture_unparsed`)
  - Notes: append-only; what no encoding of an approval's signature changes: the key and the ECDSA value `r` of its WebAuthn assertion.
    The primary key admits every gesture once, so the same signature in another encoding is refused `key_used` (`agent_hub.release.approvals._keep`; Review 2 of #4452, finding 1).
    The migration wrote the gestures of the stored approvals of both tables; of two rows with the same gesture the older one keeps it, and its notice counts both kinds.
    A stored signature the database cannot read (`hub.release_gesture_r` answers NULL) is kept with `parsed` false and the SHA-256 of `unparsed ` and its approval's ID as `gesture`; the hub reads such signatures of the approving key itself at every approval (`approvals._used_unparsed`), so none opens the repeat check (follow-up of #4452, point 4).
    The triggers `release_approval_gesture` and `release_approval_again_gesture` (`hub.release_gesture_kept`) write the gesture of every approval the inserting transaction did not keep first, also one of the previous hub code during a rolling start, and refuse it with `unique_violation` where the gesture was used before; a restore writes none (follow-up of #4452, point 5).
- Table: `release_fact`, further columns (migration `20261224102037_release_review`)
  - Columns: `approved_by` bigint[] NULL and `approved_no_access` bigint[] NULL
  - Notes: the GitHub accounts whose newest opinion approves exactly `head_sha`, those that may push to the repository (and the platform's App `dfx-agent`, ADR-1821 section 7) and those that may not; another App is in neither; NULL is not read yet.
- Table: `device_response`
  - Columns: (`request_id`,`seq`) PK, `envelope` text, `created_at`
  - Notes: no picture from runners of this release on: their `verify` response names its frame only (ADR-100 amendment of 2026-12-12); the `verify` rows written before, and those of a runner of the previous release until it is updated, carry the sealed picture (the hub cannot read the body; not deleted, E-66)
- Table: `request_binding` (ADR-1882 amendment, follow-up of #2325)
  - Columns: `request_id` uuid PK (a `device_request`, no foreign key), `credential_id` uuid
  - Notes: the record the first stored write by ID of a `claude.login` or `program.login`, or the first stored write of a `program.login` without one, named (migration `20261224005232_request_binding`, which copies the bindings of `device_request.credential_id`); a repeat of the write that names another record is refused (`requests.store.bind_record`).
    No foreign key: its check would lock the request's row (`FOR KEY SHARE`), and the credential write takes no lock on it, because a request's transitions lock request rows before the audit lock.
    The writer may select and insert only; a row is kept like its request, never updated or deleted.
- Table: `request_picture` (UNLOGGED, ADR-100 amendment of 2026-12-12)
  - Columns: `request_id` uuid PK, `frame` int (1-100), `after_seq` int (the newest response `seq` when the picture came), `envelope` text (sealed to the requester), `received_at`
  - Notes: the newest picture of a check for humans of an active `claude.login` or `program.login` only: replaced by a newer frame, deleted with the next response after its `verify`, with the end of the request's chain and by `requests.expire` after its expiry; the hub stores no pictures (never in a backup or the write-ahead log)
- Table: `sign_in_place` (UNLOGGED, migration `20270102090112_sign_in_places`)
  - Columns: (`device_id`,`id`) PK, `kind` CHECK in (`request`,`renewal`), `since`, `admitted_at` NULL, `place` int NULL (from 1 on; set exactly while `admitted_at` is NULL), `seen_at`
  - Notes: the automatic sign-ins of a device that run or wait for a place (05-runner.md §11.3, `agent_hub.requests.places`): the device's last report is the whole list, or of a list longer than 5,000 the whole of its own range, and a sign-in it does not name there is deleted.
    A row whose `admitted_at` is its `seen_at` was admitted by the last report that named it, so the device has not confirmed yet that it runs.
    `id` is the device request of a login a person asked for, else the device's name of a renewal; no foreign key.
    `since` is the time of the request, or when the hub first heard of the renewal.
    `requests.expire` deletes the rows of a device that reported nothing for 15 minutes.
- Table: `vault_item` **(new, ADR-904 S1a)**
  - Columns: `id` PK, `scope` CHECK in (`cred`,`wg`,`org`), `scope_id`, `org_id` NULL (exactly for `cred`), `kind` CHECK in (`login`,`api_key`,`mailbox`,`ssh_key`,`totp`,`certificate`,`secure_note`,`telegram_account` - the last since hub migration `20261211193612_vault_telegram`, ADR-904 S2b), `version` int, `epoch` int, `header_text`, `ct`, `sig`, `expires_at` NULL, `policy_wgs` jsonb array,
    `policy_tasks` jsonb array NULL, `policy_tools` jsonb array NULL, `policy_set_at`, `policy_set_by`, `created_at`, `created_by`, `updated_at`, `updated_by`, `revoked_at` NULL, `revoked_by` NULL (both or neither);
    `vm_task_id` NULL, `vm_until` NULL, `vm_set_at` NULL, `vm_set_by` NULL - the owner's release of the item into the work and test VMs of one task (ADR-904 decision 3, hub migration `20261211035859_vault_vm_release`; CHECK `vault_item_vm_release`: `vm_task_id`, `vm_until` and `vm_set_by` all set or all NULL; `vm_set_at` the last change);
    `vm_confirm` boolean NOT NULL DEFAULT false, `vm_sessions` uuid[] NOT NULL DEFAULT empty - the owner's optional confirmation per session of SSH forwarding with the release and the sessions confirmed since, at most 16, the newest kept (ADR-904 decision 9, hub migration `20261211055448_vault_ssh_confirm`; CHECK `vault_item_vm_confirm`: both empty or false without a release;
    a new release or its end empties them); `send_confirm_by` uuid NULL - the user every `telegram.send` with the item waits for while the owner's confirmation per message is on (ADR-904 decision 8, hub migration `20261211193612_vault_telegram`; NULL: off);
    index (`scope`, `scope_id`, `created_at` DESC, `id` DESC) for the keyset pages of `GET /v1/vault/items`, index `vault_item_counted` (`scope`, `scope_id`, `revoked_at`) for the exact figures of a collection on each of them (built concurrently, hub migration `20261227070100_vault_item_counted`), GIN (`policy_wgs`)
  - Notes: an item of the agent vault (ADR-101, hub migration `20261210225037_vault_items`): the sealed record of `04-crypto.md` §4.4a as sent and the routing metadata only - its collection (`cred` and the owner: a personal collection under the owner's `CK`, ADR-904 decision 2;
    `wg`/`org` and that scope under its `WK`/`OK`), kind, version, key epoch, expiry, policy (`NULL`: every task or tool) and revocation; name, purpose, tags and fields stay in `ct`.
    The writer may select, insert and update, never delete: a revocation is a mark (a choice of this design, not a demand of E-66); every update keeps the old values without `ct` in `row_history`, selected by the collection (`cred`: its owner).
    A collection holds any number of items
- Table: `vault_send` **(new, ADR-904 S2b; widened S2a)**
  - Columns: (`operation_id` → `operation`, `subject_id`) PK; `subject` (`vault_item` or `mailbox`), `item_id` → `vault_item` NULL, `mailbox_id` NULL (no foreign key: a deleted mailbox record takes nothing with it), `subject_id` the one of the two that is set (exactly one, by `subject`;
    set by the trigger `vault_send_subject` before every insert, so an insert of the previous release and a restored row get it alike, and held by a check), `org_id`, `wg_id`, `task_id`, `session_id`, `asked_at`, `confirm_by` NULL (set for every `mailbox` row), `until` NULL (both NULL or both set, `until` > `asked_at`), `allow` boolean NULL, `decided_at` NULL (both NULL or both set;
    only with `confirm_by`); indexes (`item_id`, `asked_at` DESC) and (`confirm_by`, `asked_at` DESC, `operation_id` DESC, `subject_id` DESC) WHERE `confirm_by` IS NOT NULL
  - Notes: the one hold of a send for the owner's confirmation (ADR-904 decision 8, `agent_hub.vault.hold`): one `telegram.send` and item the hub was asked about (hub migration `20261211193612_vault_telegram`, `agent_hub.vault.telegram`;
    the rate bound counts the item's rows) and one `mail.send` and mailbox held for the mailbox's owner (stage S2a, hub migration `20261212090949_hold_subjects`, `agent_hub.mailboxes.writing`); a held send names the user it waits for, until when, and the decision (`GET /v1/me/vault-confirmations`, `PUT /v1/vault/items/{id}/confirmations/{operation}` with the subject as `{id}`);
    kept by `hub.row_history` (the workgroup, keyed by operation and subject), never deleted.
    The message stays in the operation's sealed parameters

### 2.8 Metrics, usage, quotas

- Table: `metric_sample`
  - Columns: (`entity_kind`,`entity_id`,`ts`) PK; `entity_kind` CHECK in (`device`,`vm`,`session`); `device_id`; `cpu_ratio` real (1.0 = one core);
    `mem_used_bytes`, `mem_limit_bytes`, `disk_used_bytes`, `disk_limit_bytes`, `net_rx_bytes`, `net_tx_bytes` (counters), `uptime_seconds`, `reachable` bool, `state` text (a VM set aside after a failed restart:
    `broken`), `free_vm_slots` int NULL (unused, VM-SLOTS), `free_mem_bytes` bigint NULL, `cpus` smallint NULL (configured vCPUs of a VM or work VM sample, platform overview `03-api.md` §4.11), the memory inside a VM or work VM (`guest_mem_total_bytes`, `guest_mem_available_bytes`, `mem_reserve_bytes`, `swap_total_bytes` bigint, `mem_psi_{some,full}_avg{10,60}` real, `oom_kills` bigint,
    `mem_state` text `ok`/`tight`/`full`, `mem_alarms` text[] of `reserve`/`pressure`/`oom`; `08-monitoring.md` §1.1), all NULL for other entities (migration `0072_sample_vm_values`);
    the disk reads (DISK-SERIES, migration `20261219200000_disk_series`, `08-monitoring.md` §1): `disk_host_probe` text NULL (`ok`, `no_permission`, `not_running`, `failed`), `disk_guest_probe` text NULL (`ok`, `task_unreadable`, `not_running`, `timeout`, `failed`, `no_channel`; a VM or work VM only), `disk_avail_bytes` and `host_work_{total,used,avail}_bytes` bigint NULL (a device only),
    `guest_root_{total,used,avail}_bytes`, `guest_root_inodes_free`, `guest_task_{total,used,avail}_bytes`, `guest_task_inodes_free` bigint NULL (the task volume of a work VM only); a NULL beside a status other than `ok` is a gap with its reason, a sample without a status one of an older runner; each CHECK `>= 0` or of its statuses (`NOT VALID`, every new row checked)
  - Notes: raw, 7 h in the live table (HOT-37, ADR-111 §3), then moved to `metric_sample_removed` (§2.10).
    Since decision B of 2026-12-14 (`20261214164822_narrow_archives`) only a sample its bucket's rollup did not take in is moved there, the others are deleted without a copy: a work VM sample that did not run, one received after the rollup's `received_through`, one of a bucket without a rollup or whose rollup has no `received_through`
- Table: `metric_rollup`
  - Columns: same key with `ts` = 5-minute bucket; avg and max columns for gauges, last value for counters
    Since `20261214164822_narrow_archives` also `received_through` timestamptz NULL: the newest `received_at` of the raw samples the rollup took in, at most the pass's start minus `LATE_COMMIT_SECONDS` (NULL for a rollup written before `20261214164822_narrow_archives`)
    Since `20261219200000_disk_series` (DISK-SERIES) the disk's peaks and low watermarks of the bucket, bigint NULL: `guest_root_used_bytes_max`, `guest_task_used_bytes_max`, `guest_root_avail_bytes_min`, `guest_task_avail_bytes_min`, `guest_root_inodes_free_min`, `guest_task_inodes_free_min`, `disk_avail_bytes_min`, `host_work_avail_bytes_min`,
    and its coverage, integer NULL: `disk_probed` (the samples that carried the disk: a VM's guest read, a stopped VM's host read, a device's volume read), `disk_missing` (every other sample of a device or VM, one without any read status of an older runner included; a session is neither); `metric_sample_removed` and `metric_rollup_removed` (§2.10) take the same columns
  - Notes: 90 days in the live table, then moved to `metric_rollup_removed` (§2.10); built every 5 min
- Table: `metric_rollup_2h`
  - Columns: same key with `ts` = two-hour bucket (a multiple of 7200 s); `entity_kind` CHECK in (`device`,`session`,`workvm`); `device_id` uuid (of the newest 5-minute rollup); `samples` bigint (≥ 1);
    per gauge `cpu`, `mem_used`, `mem_limit` the samples that measured it, `<gauge>_samples` bigint, and the sum of each 5-minute average times its samples, `<gauge>_sum` numeric NULL; `cpu_seconds` bigint and `cpu_core_seconds` numeric NULL (ADR-477 §2)
  - Notes: sums, never averages, in `numeric`, so a window summed from these rows equals the same window summed from the 5-minute rollups exactly (`08-monitoring.md` §6.3).
    Filled by the rollup pass for every two-hour bucket a received sample touches, and back-filled by it in bounded steps backwards (`coarse_before`); a row is replaced only by its own recomputation (class `3c`, §2.10), none is deleted (migration `20261214200254_metric_rollup_2h`)
- Table: `device_capacity_step`
  - Columns: (`device_id` uuid, `step` integer CHECK in (300, 1800, 7200, 21600), `ts` timestamptz, a multiple of `step`) PK; `cpu_ratio`, `mem_used_bytes`, `mem_limit_bytes` double precision NULL
  - Notes: a device's averaged CPU and memory per step of the free capacity chart (`24h`, `7d`, `30d`, `90d`; `08-monitoring.md` §6.3), computed by the chart's own expression over the device's 5-minute rollups of the step, so a step read from here equals the step computed from them.
    Filled by the rollup pass for every step a received sample touches, and back-filled by it in bounded steps backwards (`steps_before`); a row is replaced only by its own recomputation (class `3c`, §2.10), none is deleted (migration `20261214230136_device_capacity_step`)
- Table: `runner_usage_entity`
  - Columns: (`entity_kind` text CHECK in (`session`,`workvm`), `entity_id` text) PK; `session_id` uuid (the session it counts for), `owner_id` uuid and `wg_id` uuid (that session's, fixed with it), `first_at` and `last_at` timestamptz (its first and last 5-minute bucket whose rollup holds a CPU value; CHECK `first_at <= last_at`);
    index `runner_usage_entity_window` (`wg_id`, `last_at`) INCLUDE (`first_at`, `owner_id`, `entity_kind`), index `runner_usage_entity_first` (`wg_id`, `first_at`) INCLUDE (`owner_id`, `entity_kind`), index `runner_usage_entity_session` (`session_id`)
  - Notes: a session or work VM that measured CPU, for the counts of the runner usage (`08-monitoring.md` §6.3): it measured in a window when its first bucket lies before the window's end and its last at or after its start, and - only when it measured before and after the window - one of its rollups inside holds a CPU value.
    A work VM counts for the session of its newest raw sample, else of its folded totals (the rule of `metric_total`); an entity without a session row has no row.
    Widened by the rollup pass for every bucket a received sample touches, and back-filled by it in bounded steps backwards (`usage_before`); none is deleted (class `3c`, §2.10; migration `20261215032233_runner_usage`)
- Table: `runner_usage_last`
  - Columns: (`wg_id` uuid, `day` date (UTC), `owner_id` uuid, `entity_kind` text CHECK in (`session`,`workvm`)) PK; `entities` integer
  - Notes: how many rows of `runner_usage_entity` of the workgroup, person and kind have their last measured bucket on that day; the rollup pass moves an entity from the day of its old last bucket to the day of its new one in the statement that widens it, so a row may hold 0.
    How many measured since a moment is the sum over the days after it and the entities of its own day; class `3c` (§2.10), none is deleted (migration `20261215032233_runner_usage`)
- Table: `runner_usage_2h`
  - Columns: (`wg_id` uuid, `ts` timestamptz a multiple of 7200 s, `owner_id` uuid, `entity_kind` text CHECK in (`session`,`workvm`)) PK; `core_seconds` numeric NULL, `cpu_seconds` bigint
  - Notes: per workgroup, two-hour bucket, person and kind the sums of `metric_rollup_2h.cpu_core_seconds` and `cpu_seconds` of its sessions and work VMs (their person and workgroup from `runner_usage_entity`), in `numeric`, so a window summed from here equals the same window summed per entity exactly.
    Filled by the rollup pass for every two-hour bucket a received sample touches, and back-filled by it with `runner_usage_entity`; a row is replaced only by its own recomputation (class `3c`, §2.10), none is deleted (migration `20261215032233_runner_usage`, which also adds the indexes `runner_usage_2h_ts` (`ts`) and `metric_rollup_2h_ts` on `metric_rollup_2h` (`ts`))
- Table: `runner_usage_day`
  - Columns: (`wg_id` uuid, `day` date (UTC), `owner_id` uuid, `entity_kind` text CHECK in (`session`,`workvm`)) PK; `core_seconds` numeric NULL, `cpu_seconds` bigint
  - Notes: the sums of `runner_usage_2h` per UTC day, recomputed from all two-hour rows of the day whenever the pass touches one of them or the back-fill reaches the day, so a long window reads a row per person and day and the two-hour rows only at its edges; class `3c` (§2.10), none is deleted (migration `20261215032233_runner_usage`)
- Table: `metric_rollup_cursor`
  - Columns: `id` smallint PK (= 1), `received_through` timestamptz, `folded_through` timestamptz NULL, `coarse_before` timestamptz NULL, `steps_before` timestamptz NULL, `usage_before` timestamptz NULL, `hours_before` timestamptz NULL, `fleet_marked_through` timestamptz NULL
  - Notes: how far the rollup pass looked and how far it folded the totals (`folded_through` NULL before the first fold; migration `0070_task_consumption`)
  - Notes: `coarse_before`: from where `metric_rollup_2h` is complete, NULL before the first back-fill step, the epoch once nothing older is left (migration `20261214200254_metric_rollup_2h`)
  - Notes: `steps_before`: the same for `device_capacity_step` (migration `20261214230136_device_capacity_step`)
  - Notes: `usage_before`: the same for `runner_usage_entity`, `runner_usage_last`, `runner_usage_2h` and `runner_usage_day`, never below `coarse_before` (migration `20261215032233_runner_usage`)
  - Notes: `fleet_marked_through`: the `received_through` up to which the rollup pass marked the steps of the fleet's charts (`fleet_work_mark`), set by each pass of this release (migration `20261228015409_fleet_marked_through`)
  - Notes: NULL or other than the cursor a pass locks (each pass of this release leaves the two equal): a pass without marks ran meanwhile, and that pass marks the rollups' 90 days once more; exported with the row, so a restored hub sees no gap
- Table: `prompt_steps_by_time`
  - Columns: `only_row` boolean PK (always true), `since` timestamptz
  - Notes: one row, seeded by migration `0083_prompt_steps_by_time` with the time it ran: steps of a main session received from then on deliver only a prompt the hub received before them, earlier steps are counted by number (`agent_hub.sessions.prompts`, 03-api.md section 4.6.4 "Delivered")
- Table: `prompt_route_start` [AO]
  - Columns: `session_id` uuid, `task_id` uuid, `created_at` timestamptz, `seq_mark` bigint (≥ 0), `sessions_before` integer (≥ 1), `recorded_at` timestamptz; PK (`session_id`, `seq_mark`, `sessions_before`); index (`task_id`, `created_at`, `session_id`)
  - Notes: the starts of the prompt routing (ADR-1191, migration `20261215234412_prompt_route_start`): a main session whose predecessor ended (`stopped`/`failed`) and hands it nothing; the routing of the later sessions reads only the sessions and prompts from the newest start before them on (`agent_hub.sessions.prompts`, "Starts").
    Each row keeps the fingerprint it was recorded with: `seq_mark` (the highest `scope_seq` of the task's prompt events in its workgroup's scope then; `scope_seq` is counted per scope) and `sessions_before` (the number of main sessions before it then); a reader uses a row only while no prompt event above the mark was received before it and the number of main sessions before it is the same.
    Written in the transaction that creates the next main session or ends its predecessor, and by the job `prompts.route_starts` for the history; derived from the sessions, transitions, audit rows and prompt events, not exported; a missing or unusable row only makes the routing read more.
    The routing reads a task's prompts from the partial index `event_task_prompt_route` of `event` and checks a row through `event_task_prompt_seq` (migration `20261215234413_prompt_route_start_index`)
- Table: `metric_total`
  - Columns: (`entity_kind`,`entity_id`) PK, `entity_kind` CHECK in (`session`,`workvm`); `session_id` uuid, `task_id` uuid (indexed); `samples` bigint (≥ 1), `measured_seconds` bigint, `cpu_seconds` bigint, `cpu_core_seconds` double precision NULL, `cpu_peak` real NULL, `mem_seconds` bigint, `mem_byte_seconds` double precision NULL, `mem_peak_bytes` bigint NULL, `first_at`, `last_at` timestamptz,
    `net_tx_last` bigint NULL (≥ 0)
  - Notes: the CPU and memory of a session or work VM folded from its final rollups by the rollup pass (ADR-477 §2): covered seconds 15 s per sample, at most 300 s per bucket; the integrals are the bucket averages times the seconds they cover; NULL = never measured.
    A work VM belongs to the session of its newest raw sample.
    `net_tx_last`: the newest egress counter folded, where the next fold's egress continues (ADR-477 §7).
    Kept after the rollups (migration `0070_task_consumption`)
- Table: `device_load`
  - Columns: (`device_id`,`measured_at`) PK; `device_id` → `device` (no ON DELETE CASCADE); `measured_at` timestamptz (the hub's clock at the receipt of the heartbeat); `cpu_use_pct`, `memory_use_pct`, `score` smallint, each CHECK 0-100;
    `free_milli` smallint NULL CHECK 0-1000, `free_binding` text NULL (`cpu`, `memory` or `disk`), `free_cpu_milli`, `free_memory_milli`, `free_disk_milli` smallint NULL CHECK 0-1000 (hub migration `20261222145000_device_free_figure`, checks NOT VALID: the rows before it hold NULL)
  - Notes: the load measurements of the devices (rule E-71, ADR-819 §3, hub migration `20261210092700_device_load`): one row per heartbeat that carries a measurement - the regular heartbeat every 15 s per online device (an early heartbeat and the later frames of a split one carry none), 5 760 rows per device and day, about 2.1 million per device and year -,
    with the score the hub computed (`agent_hub.scheduler.core.score`: the larger of the two percentages).
    With it the free figure of the same heartbeat (ADR-2020 D-2020-15, `agent_hub.scheduler.core.free_share`): the smallest of the free shares of CPU (`1 - cpu_use_pct/100`), memory (`1 - memory_use_pct/100`) and disk, each clamped to 0..1 in thousandths and rounded down.
    The disk share is the room a new session VM may still be promised in the container (`diskroom.session_room_mib` with the hub's reservations on the device) divided by the reported `disk_container_size_mib`.
    The binding resource is the one with the smallest share, the first of cpu, memory, disk among equal shares.
    Without disk figures or the container's size the disk share, the figure and the binding are NULL.
    So they are for a measurement recorded after its connection ended whose disk figures are not those of the stored `device.capacity`, against which the reservations are counted ([ADR-4674](../adr/4674-data-between-two-devices-passes-a-process-of-its-own.md)).
    The CPU and memory shares are stored either way; the rows before the migration hold NULL in all five.
    **Append-only** (E-66): the writer holds SELECT and INSERT only, triggers refuse UPDATE, DELETE and TRUNCATE, no job prunes, rolls up or replaces a row, and a measurement at a time the history already holds stays as it is.
    Kept without a bound by decision (`agent_hub/storage/bounds.py`); exported by the backup.
    It starts empty: the order it replaces (ADR-626) stored no figure.
    Not the monitoring series: `metric_sample` keeps its `cpu_ratio` (a 1-second sample for the charts, sent through the outbox, pruned and rolled up) with its formula and its values untouched
- Table: `device_vm_queue`
  - Columns: `device_id` PK → `device` ON DELETE CASCADE, `ts`, `counts` jsonb (object), `entries` jsonb (array)
  - Notes: the newest VM start queue of each device (VM-QUEUE, hub migration `0068_device_vm_queue`, `08-monitoring.md` §4.2): what its newest device sample with `vm_queue` reported – the waiting VM starts per kind and the oldest 100 with kind, task, requested size, since and reason; an older sample never replaces it;
    a newer sample always moves `ts` and `counts`, but keeps the stored `entries` when its entries name the same requests in the same order and each `since` lies less than 1 s from the stored one (`SINCE_JITTER`, `agent_hub.outbox.handlers_metrics.steady_entries`: the jitter of runners that derived `since` anew at every sample, task 01a2699c); a replaced queue is kept in `row_history` (§2.10);
    exported since E-66, only for the devices the organization owns and only with the entries that name its own tasks
  - GIN index `device_vm_queue_task` (`entries` `jsonb_path_ops`) (ADR-1191, #2046, built concurrently, hub migration `20261224093002_device_vm_queue_task`): the queues that hold a start of a task (`agent_hub.capacity.room.NEED_QUEUES`, `entries @> [{"task_id": ...}]`), so that read expands no queue of another device.
- Table: `metric_latest`
  - Columns: (`entity_kind`,`entity_id`) PK, `ts`, `device_id` uuid, `session_id` uuid NULL, `state` text, `mem_used_bytes` bigint NULL, `guest_mem_available_bytes` bigint NULL, `mem_reserve_bytes` bigint NULL, `load1` real NULL, `mem_psi_some_avg60` real NULL, `mem_psi_full_avg60` real NULL; index `metric_latest_recent` (`entity_kind`, `ts`) with `entity_id`, `device_id`, `session_id` and `state`
  - Notes: the key, device, session and state of the newest `metric_sample` of every sampled device, VM, session and work VM (hub migration `20261219175412_metric_latest`), kept by the outbox handler of `metrics` in the transaction of the samples (`agent_hub.outbox.handlers_metrics.LATEST`); an older sample never replaces it;
    with the six figures of that sample the density order of the device state reads (`handlers_metrics.LATEST_VALUES`, hub migration `20261223013000_metric_latest_values`), so that request reads no raw sample (`agent_hub.placement.density.STATEMENT`, V1 of the hub call inventory); NULL where the sample had none;
    the placement judges the free room of the session VMs by the same figures (`agent_hub.scheduler.sessionvms.STATEMENT`, ADR-3028);
    the platform overview finds the work and CI VMs sampled within its window through it instead of every raw sample of that window (rule E-87); derived from the samples, so a replaced row is not kept (§2.10, class `3c`); exported with the device's samples
- Table: `fleet_answer`
  - Columns: `id` PK (1), `seq` bigint (0), `began_at` timestamptz, `wanted` boolean, `built_at` timestamptz NULL, `overview` bytea NULL (storage external), `checks` jsonb NULL, `marks` jsonb NULL, `pages` bytea NULL, `pages_of` bigint NULL (both or none), `form` smallint (0), `moved` text NULL
  - Notes: the newest answer of `GET /v1/platform/fleet` the hub built outside the request (ADR-1191 §4, hub migration `20261226085904_fleet_answer`, `agent_hub.platform.fleet_store`):
    its number (`seq`, one more with every answer stored), the hub time it was built for (`built_at`), the answer as the hub writes it without the reader's own parts, the orgs' own parts of the CI checks and what each listed device held in the build's snapshot of its state, pause and class;
    `seq` and `built_at` name the answer together, as `seq` starts again when the row is written anew: a hub process that holds the bytes of that answer reads only the two with the right;
    `pages` the index of that answer the same build prepares - where each row begins, its rank in every order, what the filters compare and the numbers the pages show (hub migration `20261227124027_fleet_answer_pages`, `agent_hub.platform.fleet_pages.prepared`) -, so that a page reads only its rows;
    `pages_of` the `seq` of the answer the index belongs to: a hub of an earlier release stores an answer without one, and its reader makes it then;
    `form` the form of the answer's fields (hub migration `20261227182414_fleet_answer_form`, `fleet_store.FORM`): a hub reads only an answer of its own form, never one a release with other fields stored;
    `moved` what an operator, a release or the platform log changed of the devices since the build, as JSON: the devices that left, the changed values of the others, the figures and totals as they stand then, and what each changed device held, which a read compares with the device;
    `moved` (hub migration `20261229201500_fleet_answer_moved`, `fleet_store.lay`) is stored when the change is made and with every build, so no request counts it (KONZEPT E-101), and it is NULL while nothing changed;
    `began_at` when the newest build began (the next begins at least a second later), `wanted` a build is due since then (a read, the hub's start, or a renewal while a read's span lasts); no row before the first build was asked for; derived, so a replaced row is not kept (§2.10, class `3c`) and no export carries it
- Table: `fleet_device_step`
  - Columns: (`device_id` uuid, `step` integer CHECK in (300, 1800, 7200, 21600), `ts` timestamptz, a multiple of `step`) PK; `measurements` integer (≥ 1), `figures` integer (0..`measurements`), `cpu_use_sum`, `memory_use_sum`, `disk_use_milli_sum`, `use_milli_sum` bigint (≥ 0), `cores` integer NULL (≥ 1);
    `free_pct`, `free_cpu_pct`, `free_memory_pct`, `free_disk_pct` double precision NULL; index `fleet_device_step_ts` (`step`, `ts`)
  - Notes: the sums of a runner device's load measurements (`device_load`) per step of the fleet's charts (ADR-3035, hub migration `20261226213000_fleet_steps`).
    A row holds how many there are and how many carry a free figure, the sums of the CPU and memory use in percent and of the disk share's use (1000 - `free_disk_milli`) and the load figure's in thousandths, and the cores the device reported when the step was computed.
    The load figure's use is 1000 - `free_milli`, each measurement's rounded up to a whole percent as the device table rounds it (hub migration `20261227221157_fleet_step_late_and_redo`).
    `free_pct`, `free_cpu_pct`, `free_memory_pct` and `free_disk_pct` are what the page of the device shows (KONZEPT E-101): 100 less the averaged load figure, CPU, memory and disk use, with one decimal place, a half of the use rounded up.
    The trigger `fleet_device_step_free` writes them with every insert and update, also of the hub of the release before (hub migration `20261228174450_fleet_step_free`); the first and the last are NULL without a figure, and all four in a step no range of the charts showed when that migration ran, until the redo reached it (the migration filled the others).
    Written by the job `monitoring.fleet_steps` (`agent_hub.platform.fleet_steps`): the 300-s steps from the measurements, the longer ones from the 300-s steps; a row is replaced only by its own recomputation (class `3c`, §2.10), none is deleted; the central executors' hosts have none; exported with the device's samples
- Table: `fleet_platform_step`
  - Columns: (`step` integer CHECK in (300, 1800, 7200, 21600), `ts` timestamptz, a multiple of `step`) PK; `devices`, `measured` (0..`devices`), `cores` integer (≥ 0), `use_core_milli` numeric (≥ 0), `core_seconds` numeric NULL (≥ 0), `free_pct` double precision NULL
  - Notes: the load and the work of the whole platform per step (ADR-3035, hub migration `20261226213000_fleet_steps`).
    A row holds the runner devices with a measurement, those with a figure and known cores and their cores, the sum of each one's averaged load figure times its cores (the platform's load is that sum over `cores`), and the CPU core-seconds the sessions and work VMs measured (`metric_rollup`, the term of the runner usage, ADR-477; NULL when none measured CPU).
    `free_pct` is the free capacity of the platform as the overview and its chart show it (KONZEPT E-101): 100 less that load, with one decimal place, a half of the load rounded up, NULL while `cores` is 0.
    The trigger `fleet_platform_step_free` writes it with every insert and update (hub migration `20261228174450_fleet_step_free`); that migration filled the steps the ranges of the chart can show, an older one has none until the redo reached it.
    Written by the same job from `fleet_device_step` and `metric_rollup`; a row is replaced only by its own recomputation (class `3c`, §2.10), none is deleted; no organization's data, so no export carries it, and a restored hub computes it again
- Table: `fleet_step_cursor`
  - Columns: `id` smallint PK (= 1), `computed_through` timestamptz NULL, `backfill_before` timestamptz NULL, `backfill_done` boolean (default false), `received_through` timestamptz NULL, `redo_before` timestamptz NULL
  - Notes: how far the job `monitoring.fleet_steps` computed (the end of the newest 300-s step; NULL before its first pass) and how far its back-fill reached backwards (the start of the oldest step computed; `backfill_done` once it reached the oldest measurement or the start of the rollups' 90 days); seeded by its migration, not exported (hub migration `20261226213000_fleet_steps`).
    `received_through`: nothing reads or writes it any more (hub migration `20261228004001_fleet_work_mark`); it stays for the hub of the release before (a rollback without a migration), which read the late work from `metric_sample` by `received_at` up to it (hub migration `20261227221157_fleet_step_late_and_redo`).
    `redo_before`: the stored steps from there backwards to `backfill_before` are recomputed once more, one longest step per pass, then NULL - set to `computed_through` so the steps stored before take the load figure rounded per measurement (hub migration `20261227221157_fleet_step_late_and_redo`).
    Hub migration `20261228174450_fleet_step_free` sets it once more, so the steps no range shows take their free percentages too.
    The redo recomputes the load alone and leaves a step's `core_seconds` and the `cores` of its device steps of every length exactly as stored, also NULL
- Table: `fleet_work_mark`
  - Columns: `ts` timestamptz PK, a multiple of 21600 s; `marks` bigint (≥ 1, default 1), `done` bigint (0..`marks`, default 0); partial index `fleet_work_mark_open` (`ts`) WHERE `done` < `marks`
  - Notes: the longest steps of the fleet's charts whose work of sessions and work VMs a rollup pass changed (ADR-3035, hub migration `20261228004001_fleet_work_mark`).
    The pass (`agent_hub.monitoring.rollup.mark_fleet_steps`) inserts a row or counts `marks` up for every such step but the one that holds its clock, last in the transaction in which it writes the rollups and prunes their raw samples.
    After a pass that set no marks (`metric_rollup_cursor.fleet_marked_through` NULL or other than the cursor it locked: the release before) it marks every 21600-s step of the rollups' 90 days once more, in one statement (hub migration `20261228015409_fleet_marked_through`).
    The job `monitoring.fleet_steps` takes at most eight open rows (`done` < `marks`) per pass: first those whose step reaches the rollups' retention edge within 24 hours, oldest first, then the others, newest first.
    It recomputes the platform steps of each that ends after the rollups' retention and raises `done` to the count of marks it read right before it moves its cursor, so a mark set again meanwhile stays open.
    An update only adds (class `additive`, §2.10, bounds class `record`); no row is deleted, at most four rows a day; no organization's data, so no export carries it, and a restored hub computes every step again from its seeded cursor
- Table: `workvm_assignment`
  - Columns: (`vm_id`,`session_id`) PK, `device_id` uuid, `ts`, `role` CHECK in (`task`,`session`,`run`,`ci`,`browser`,`login`), `image` text NULL, `executing` boolean, `check_id` text NULL, `check_name` text NULL, `head_sha` text NULL (a check only on a VM of role `ci`)
  - Notes: what each work VM carries now as the `assignment` of its newest `metric_sample` that named one (hub migration `20261221090000_workvm_assignment`, contracts/changes/FLEET-ASSIGNMENT.md), kept by the outbox handler of `metrics` (`agent_hub.outbox.handlers_metrics.ASSIGNMENT`); an older sample never replaces it; never deleted (E-66), a change of what it carries kept in `row_history`;
    read only by its key for the work VMs `GET /v1/platform/fleet` lists; exported with the device's samples
- Table: `usage_counter`
  - Columns: `session_id` PK, `requests`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `thinking_tokens`, `cost_micro_usd` bigint, `cost_basis` CHECK in (`provider`,`list_price`,`subscription_equivalent`), `context_used_tokens`, `context_window_tokens`, `last_provider` text NULL, `updated_at`
- Table: `usage_model_counter`
  - Columns: (`session_id`,`model_id`) PK, `model_id` text (1–200 characters), `requests`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `thinking_tokens`, `cost_micro_usd` bigint (≥ 0, default 0)
  - Notes: the `usage_counter` counters per session and model (ADR-477 §1): the `usage` item adds its delta to the item's `model`, else the session's `model_id`, no row without either; migration `0070_task_consumption` took the existing counters over with the session's model
- Table: `market_price`
  - Columns: `id` bigint PK (≥ 1); `resource` CHECK in (`vcpu`,`memory`,`disk`,`egress`,`mac`), `unit` CHECK in (`vcpu_hour`,`gib_hour`,`gib_month`,`gib`,`hour`; one per resource), `price_pico_usd` bigint (the USD price × 10¹², exact;
    0–10¹⁵), `provider` (1–200), `product` (1–500), `region` (1–200), `price_page` (the provider's price list, `https://`, ≤ 2000), `read_on` date, `valid_from`, `created_at` timestamptz; UNIQUE (`resource`,`valid_from`)
  - Notes: the market prices of the USD equivalent (ADR-477 §7), each with its source; append-only (the writer may only insert); a price applies from `valid_from` on.
    Migration `0070_task_consumption` brings the vCPU, memory, disk and egress prices of Google Cloud and the dedicated Mac price of AWS, read on 2026-12-02; the operator adds further ones (`agent-hub consumption price add`)
- Table: `reservation_counter`
  - Columns: (`session_id`,`vm_id`,`resource`,`price_id`) PK; `vm_id` text (1–63), `vm_kind` CHECK in (`session`,`work`,`ci`,`mac`), `resource` CHECK in (`held`,`vcpu`,`memory`,`disk`,`mac`,`egress`), `price_id` bigint (≥ 0; 0: no price in force), `quantity` bigint (≥ 0, default 0)
  - Notes: the capacity a VM reserved for a session over the time it was held (ADR-477 §7), from the `runtime` items of every device: `held` ms, vCPU-ms, MiB-ms, GiB-ms of disk, ms of a Mac, per market price in force at its time;
    and the network egress of a session or work VM in bytes (`egress`, `vm_id` the entity), which the rollup pass adds as it folds the final buckets, at the price in force at each bucket's start (migration `0070_task_consumption`)
- Table: `cost_hour`
  - Columns: (`hour`,`session_id`,`source`,`model_id`,`price_id`,`spread`) PK; `hour` timestamptz (a whole UTC hour), `session_id`, `task_id`, `org_id`, `wg_id` uuid; `source` CHECK in (`tokens`,`held`,`vcpu`,`memory`,`disk`,`mac`,`egress`), `model_id` text (`''`: none or not `tokens`), `price_id` bigint (≥ 0;
    0: none in force, or `tokens`/`held`), `quantity` bigint (≥ 0), `value_micro_usd` bigint (≥ 0; `tokens` only), `spread` bool; indexes (`org_id`,`hour`), (`session_id`); writer: select, insert, update (no delete, E-66)
  - Notes: the computed costs per UTC hour (ADR-1010 §4, hub migration `20261212093011_cost_hour`; its `schema_version.applied_at` is `recorded_since` of the answers;
    `agent_hub.costs.record`): the `usage` item adds its token and `cost_micro_usd` delta to the hour of its request (its `at`, clamped to the receive time and the session's start, as its real charge), the `runtime` item its `reservation_counter` rows split over the hours of `[from, to)`,
    the egress fold each final bucket's bytes to the hour of its start - each in the transaction of the counter it mirrors; resource rows are priced at read (`prices.AMOUNT_SQL`).
    The migration back-filled the existing session totals evenly over each session's lifetime (`spread` true).
    The same `usage` item also writes `token_usage` (ADR-896 §8), a different job: per five-minute slot and person by access kind, its slot clamped to the receive time only, its history before its migration only the subscription-served requests without value - so `cost_hour` keeps its own token rows (ADR-1010, Alternatives considered).
    Read by the cost monitoring (03-api.md §4.11b), its whole UTC days from the kept sums below; statement triggers `cost_hour_day_delta`, `cost_hour_day_delta_change` and `cost_hour_day_delta_delete` (enabled always) leave the difference of every statement in `cost_day_delta`
- Table: `cost_day_delta` (ADR-1010 §4a, hub migration `20261226115850_cost_day`)
  - Columns: `id` bigint identity PK, `org_id`, `hour`, `session_id`, `task_id`, `source`, `model_id`, `spread` as in `cost_hour`; `quantity`, `amount` (micro-USD, rounded once per hour row), `unpriced` (the quantity without a price) bigint, each the change; index (`org_id`,`hour`)
  - Notes: inserted only by the trigger function `hub.cost_day_delta` in the writer's transaction, none for a statement that changes nothing; the job `costs.days` folds and deletes the rows every 10 s, a request adds those not folded yet.
    With `agent_hub.restoring` on the function writes none and sets the organization to `building`
- Table: `cost_day`
  - Columns: (`org_id`,`day`,`source`,`spread`) PK; `day` date (UTC); `quantity`, `amount` bigint[24] (element k: the sum of the day's hours before hour k), `unpriced` bigint (the whole day)
  - Notes: the kept sums of `cost_hour` per type; this and the following tables are written only by the job `costs.days` (`agent_hub.costs.kept`, an advisory lock), derived from `cost_hour`, in no export
- Table: `cost_day_task`
  - Columns: (`org_id`,`day`,`task_id`) PK; bigint `amount_<type>` (`tokens`, `vcpu`, `memory`, `disk`, `mac`, `egress`), `quantity_<type>` (also `held`), `unpriced_<type>` (without `tokens`), `amount_spread` (of the back-filled hours)
- Table: `cost_day_task_hours`
  - Columns: (`org_id`,`day`,`task_id`) PK; `amount` bigint[144]: 24 running sums per type, in the order of `amount_<type>`
- Table: `cost_day_session`
  - Columns: (`org_id`,`day`,`session_id`) PK; `tokens`, `value` (micro-USD) bigint
- Table: `cost_day_model`
  - Columns: (`org_id`,`day`,`model_id`) PK; `tokens`, `value` bigint
- Table: `cost_day_task_model`
  - Columns: (`org_id`,`day`,`task_id`,`model_id`) PK; `tokens`, `value` bigint
- Table: `cost_day_org`
  - Columns: `org_id` PK, `state` CHECK in (`building`,`ready`), `cursor_day` date NULL (the next day of the running backfill or check), `ready_at`, `checked_at` NULL, `drifts` integer (default 0), `drift_at` NULL
  - Notes: a request reads the sums of an organization that is `ready` or has no row (it had no hour row at the migration), else the hour rows; `drifts` counts the days the daily check found different and repaired
- Table: `subscription_tier_price` [AO]
  - Columns: (`org_id`,`tier`,`valid_from`) PK; `tier` text CHECK in (`pro`,`max_5x`,`max_20x`,`team_standard`,`team_premium`,`enterprise` and the plans of the second provider below), `monthly_price_micro_usd` bigint NULL (0–10¹²; null: no price from then on), `set_by` uuid
  - The plans of the second provider, since hub migration `20261227164258_ai_value_second_program_tiers`: `openai_plus`, `openai_pro_100`, `openai_pro_200`, `openai_pro_500`, `openai_business_standard`, `openai_business_premium`, `openai_enterprise`, `openai_edu`
  - Notes: an organization's monthly price of one subscription of a tier (ADR-1164 §4, hub migration `20261214135959_ai_value_settings`), written by an admin with `PUT /v1/orgs/{org}/costs/value/settings`; a tier's price at a time is its row with the latest `valid_from` at or before it, before its first row the first row; a later row applies from its `valid_from` on only.
    Read by the AI value overview and `GET /v1/orgs/{org}/costs/value/settings` (03-api.md §4.11b)
- Table: `subscription_tier_assignment` [AO]
  - Columns: (`org_id`,`credential_id`,`set_at`) PK; `credential_id` uuid (no foreign key: the assignment outlives its record), `tier` NULL (the list of `subscription_tier_price`; null: no tier), `set_by` uuid
  - Notes: the tier an organization's admin gives a subscription record, whose plan the hub cannot read (ADR-1164 §3); the newest row is the tier (same migrations); the hub writes only a plan of the record's provider
- Table: `unheld_cost_hour`
  - Columns: (`hour`,`device_id`,`bearer_kind`,`bearer_id`,`vm_id`,`resource`,`price_id`) PK; `hour` timestamptz (a whole UTC hour), `device_id` uuid, `bearer_kind` CHECK in (`workgroup`,`device`,`mac`), `bearer_id` text, `org_id` and `wg_id` uuid (set for a workgroup bearer), `vm_id` text, `vm_kind` CHECK in (`session`,`work`,`ci`,`mac`);
    `vm_class` text NULL (the form of a class name; NULL for a device without a class), `resource` CHECK in (`held`,`vcpu`,`memory`,`disk`,`mac`), `price_id` bigint (≥ 0; 0: none in force), `quantity` bigint (≥ 0); writer: select, insert, update (no delete, E-66)
  - Notes: the computed consumption of the VMs no session held - a workgroup's idle VM, a pool VM, a dedicated Mac between tasks - per UTC hour with the market price of its time (ADR-1085 D15, hub migration `20261214122510_unheld_cost_hour`, `agent_hub.consumption.unheld`).
    `vm_class` is the device's stored class at the row's first item of the hour; no row is a charge
- Table: `mac_booking`
  - Columns: `id` PK, `org_id`, `wg_id`, `device_id` uuid, `operation_id` uuid UNIQUE NULL (the `mac.request` that booked it), `booked_by` uuid NULL (the member who booked it; exactly one of the two),
    `state` CHECK in (`pending`,`active`,`ended`,`void`), `minimum_hours` int (24–10080), `created_at`, `started_at` NULL, `minimum_until`, `ends_at` (≥ `minimum_until`), `ended_at` NULL, `ended_by` uuid NULL, `minimum_charged` bool,
    `duration_minutes` int NULL (15–10080, the longest duration the requests and members that booked or took it asked for, never lowered; the start sets `ends_at` to at least start plus it; migration `20261214170512_mac_booking_duration`);
    one live booking per workgroup (`mac_booking_live`); writer: select, insert, update (no delete, E-66; the history of `state`, `minimum_until`, `ends_at`, `ended_at`, `ended_by`, `duration_minutes` is kept)
  - Notes: a dedicated Mac booked by a workgroup for at least 24 hours (ADR-1106, hub migration `20261214091252_mac_booking`, `agent_hub.macbooking.store`)
- Table: `mac_booking_holder`
  - Columns: `id` PK, `booking_id` FK, `seq` int (UNIQUE with `booking_id`; the runner carries out only a higher one), `session_id`, `task_id` uuid, `operation_id` uuid UNIQUE NULL (the `mac.request` that took the Mac), `assigned_by` uuid NULL (the member who gave it; exactly one of the two),
    `assigned_at`, `unassigned_at` NULL, `reason` CHECK in (`moved`,`released`,`ended`,`session_ended`,`task_closed`,`request_failed`) NULL, `release_operation_id` uuid UNIQUE NULL; at most one open row per booking; writer: select, insert, update (no delete, E-66)
  - Notes: the sessions of the workgroup that held the booked Mac, in order (ADR-1106 §3)
    The reasons `session_ended`, `task_closed` and `request_failed` exist since `20261225070813_mac_booking_holder_end_reasons`, with the partial indexes `mac_booking_holder_open_session` and `mac_booking_holder_open_task` of the open rows.
- Table: `quota_snapshot`
  - Columns: (`owner_id`,`window`) PK, `used_percent` real, `resets_at`, `severity` NULL, `fetched_at`, `device_id`, `whole_at` timestamptz NULL (hub migration `20261229114500_quota_whole_at`), `mark` text NULL (hub migration `20261229131500_quota_mark`),
    `shown_at` timestamptz NULL (hub migration `20270101183042_quota_shown_at`)
  - Notes: windows `five_hour`, `seven_day`, `weekly:<model>`; an `unavailable` report of the polling device deletes the owner's rows from before it (KOR-05)
  - Notes: `whole_at` is the time of the newest complete reading or refusal, the same in every row of the owner; null: only partial readings are known
    `mark` is the SHA-256 (hex) of the owner's windows with all their times, the same in every row, and says that the times belong to the windows (`agent_hub.subscriptions.order.mark_of`).
    Rows without a mark, or with one that is not theirs, are of the hub before the column, which also runs after a rollback: they are one whole reading of the time of the newest window, and only the windows of the device that reported that one stand.
    Every reader shows the same windows (`agent_hub.subscriptions.order.of_owner`): `GET /v1/me/quotas`, `GET /v1/orgs/{org}/quotas`, `GET /v1/me/subscriptions`, the access decision and a move.
    A new primary record of the program whose readings are kept here deletes the rows of the one before, those of `quota_unreadable` as well (ADR-1892 §6d)
  - Notes: `shown_at`, the same in every row of the owner, is the newest time a reading showed that the login works: the time of the reading, never later than the time the hub received it (ADR-4686 section 3).
    `fetched_at` is a time of the device's clock and decides the order of the reports alone; a clock that runs fast proves nothing from after the arrival of its reading.
    A refusal from after it ends it, and null says that the hub does not know when it received the reading, as for every row of the hub before the column: that reading proves nothing of the login.
- Table: `quota_unreadable` (KOR-40, hub migration `0016_quota_unreadable`)
  - Columns: `owner_id` PK, `since`, `device_id`, `refused_at` timestamptz NULL (hub migration `20261229080600_quota_unreadable_refused_at`)
  - Notes: the refusal of a reading that is kept in `quota_snapshot`: `since` is its start, `refused_at` its newest refused reading (null: that of `since`, in a row the hub before the column wrote), `device_id` the device of that one
  - Notes: the reports of a subscription follow one rule in whatever order they arrive, here and in `subscription_quota` (`agent_hub.subscriptions.order`).
    The newest observation says whether the subscription is readable; at the same time a reading that worked goes before a refusal.
    A further refusal keeps the start, and a reading that worked, not older than the newest refusal, ends the refusal.
    A late reading that worked, from the start of the refusal or after it but before the newest one, moves the start to the newest refusal: the only refusal known to follow it.
    No other late report changes whether the subscription is readable nor since when not.
    Each window counts by the time it was observed at.
    A complete reading ends every window observed before it that it does not name, a partial one no window, and a late reading brings none back that a newer complete one left out.
    A refusal ends the windows as a complete reading without windows does, also when it is late.
    Of two readings that name a window at the same time the higher use stands, then the later reset, then the severity, whichever arrives first.
    Both tables keep, compare and show the use as one number, the shortest of the same `real` (`agent_hub.subscriptions.order.used_of`): 99.999999 is 100.
    A row of `subscription_quota` with more digits, from the hub before, keeps its mark and is shown the same way.
    No number bounds the windows that stand, and every answer names all of them.
    The reports of one subscription are kept one after the other: each holds the row of its record in `credential` until its transaction ends, as a move or a removal of the record does.
    Partial are the windows an answer of the provider named to the central model relay; complete is every reading of the second program, one that names the `account_ref` or the week of a model, and one of a device that is no platform device.
    A reading of the first program that names 16 windows, the most a report may name, is partial as well, since the runner may have cut the rest.
    A poll of a platform device that shows none of these counts as partial: a window it leaves out stays until its reset has passed or a complete reading comes.
- Table: `subscription_use`
  - Columns: `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `pool` bool, `orgs` jsonb (array of organization IDs), `set_at`
  - Keys: GIN index (`orgs`) (`subscription_use_orgs`, hub migration 0034); index (`credential_id`) WHERE `pool` (`subscription_use_pool`, hub migration `20261223182610_subscription_use_pool`), the indexed path of the volume bound's pool branch (ADR-1907 section 7a)
  - Notes: the plaintext mirror of a subscription's sealed use, of both programs (ADR-1882 as amended on 2026-12-27; KOR-69, hub migration 0034, ADR-090 §3), sent by the owner's client;
    a record of the second program that becomes an organization's without a mirror gets the one that names this organization (triggers `credential_org_use_insert` and `credential_org_use_move`, hub migration `20261227160000_subscription_org_use`, which also wrote it for the stored organization records of that program);
    one of the first program gets it from the client that sealed it or from the login of a runner with `model.program_personal`, else it has none and is measured only;
    a person's primary record has none and serves that person's sessions alone;
    the one rule of the list and the placement reads it (`agent_hub.subscriptions.shared.released_in`, ADR-788: an organization counts while the owner is an active member of it, the pool with the role `operator` and the log's grant):
    for a record an organization owns that organization itself counts (ADR-1892); the mirror decides
    which other users see the subscription under `shared` of `GET /v1/me/subscriptions` and its history (ADR-703 §1) and which devices hear of it, each row with the organizations it is released for (`device/state` `subscriptions.shared`); the runner uses it only for those and only while the sealed use allows them as well
- Table: `subscription_usage`
  - Columns: (`credential_id` → `credential` ON DELETE CASCADE, `slot`, `user_id`, `session_id`) PK, `owner_id`, `org_id`, `requests`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens` (bigint ≥ 0); indexes (`user_id`, `slot`), (`owner_id`), (`session_id`) (hub migration `0078_subscription_usage_session`)
    A further index (`org_id`, `slot`, `credential_id`) served the AI value overview (hub migration `20261214135959_ai_value_settings`).
    The index (`org_id`, `credential_id`, `slot`) replaces it (hub migration `20261215104012_subscription_usage_org_credential`): the AI value overview finds the subscriptions that served an organization in a span, and its settings write whether a named one ever served it, by probes per subscription instead of reading the usage rows.
  - Notes: the tokens of each person on each subscription per five-minute slot and session (KOR-75, hub migration 0042, ADR-103 §1): added from `usage` items with `subscription_id`, kept only when the record may serve the session; the person is `triggered_by` (a prompt author of the task) or the session's owner; counts only, no content.
    Read per session as well (ADR-103 §5): `GET /v1/sessions/{session}`, the session rows of `GET /v1/tasks/{task}/consumption` and `by_session` of `GET /v1/me/subscriptions/usage` sum the rows of a session per record;
    the runner names the record that served each request, as the request's own `usage` record names it (`model.served`), so requests that end after the session moved or stopped count for the subscription that served them.
    A record of either program serves by its row of `subscription_use`, a person's primary one that person's sessions without it (ADR-1882 amendment of 2026-12-27).
    The owner's own ID in `orgs` of a person's record is the use for the own sessions of that person, in whatever organization (ADR-1882 amendment of 2026-12-28).
    For a session of an admin's private organization, while the switch `admin_private_accesses` is on, a use of a record released to an organization its owner is an active admin of is kept as well, with `org_id` the session's own organization (ADR-1907).
- Table: `subscription_usage_hour`
  - Columns: (`credential_id` → `credential` ON DELETE CASCADE, `hour`, `user_id`, `session_id`) PK, `last_slot`, `requests`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens` (bigint ≥ 0); index (`user_id`, `credential_id`, `hour`)
  - Notes: the sums of `subscription_usage` per UTC hour (ADR-103 §6, hub migration `20261225031248_subscription_usage_hour`), added by a trigger of that table with every insert and update;
    read for the running windows of `shared` of `GET /v1/me/subscriptions` and for the spans of `GET /v1/me/subscriptions/usage`.
- Table: `subscription_usage_hour_fill`
  - Columns: `id` PK (1), `filled_from`, `filled_to`
  - Notes: one row, from which hour on the sums are complete, moved by the job `subscriptions.fill_usage_hours`; no row: it has not started, and every hour is read from the five-minute rows.
- Tables: `subscription_usage_org_day`, `subscription_usage_person_day` (ADR-2880, hub migration `20261226115432_usage_day`)
  - Columns: `credential_id` → `credential` ON DELETE CASCADE, `org_id`, `minute` smallint (0 to 55 in steps of 5), `day` date, `h0` to `h23` bigint, in `subscription_usage_person_day` also `user_id`;
    PK (`credential_id`, `minute`, `day`, `org_id`) and (`user_id`, `minute`, `day`, `credential_id`, `org_id`), there also the index (`credential_id`)
  - Notes: the tokens (the sum of the four token counts) of `subscription_usage` in the 24 hours from `day` 00:00 UTC plus `minute` on, written by the job `subscriptions.sum_usage_days` alone;
    read by `GET /v1/me/subscriptions/usage/hours`.
- Table: `subscription_usage_late` (ADR-2880, hub migration `20261226115432_usage_day`)
  - Columns: `id` bigint identity PK, `slot`, `credential_id` → `credential` ON DELETE CASCADE, `org_id`, `user_id`, `tokens` bigint (a difference, also below zero); indexes (`credential_id`, `slot`), (`user_id`, `slot`)
  - Notes: what a write added to an hour of `subscription_usage` that is in the day rows already, inserted by the trigger `subscription_usage_late` of that table with every insert and update;
    the job moves the rows into the day rows, and a reader adds those still here.
- Table: `usage_day_fill` (ADR-2880, hub migration `20261226115432_usage_day`)
  - Columns: `source` PK (`token_usage`, `subscription_usage`), `folded_from`, `folded_to`, `fill_to` (full UTC hours)
  - Notes: which hours of a source are in its day rows (from `folded_from` to `folded_to`) and where the past ends, moved by the job `subscriptions.sum_usage_days` with each step; no row: none is.
    Of the hours of a span that are not summed an answer reads those that ended since from the five-minute rows, a few per statement, and names older use that is missing (`prepared` false, `agent_hub.subscriptions.usagedays`).
    A slot written later that is older than `fill_to` moves `fill_to` back, and the job sums the hours down to it.
    At every start of the hub the job's first pass writes the rows when they are missing and sums what is not summed, at the first start the whole past, before the hub serves a request, for at most 30 s (`agent_hub.subscriptions.jobs.DAY_START_SECONDS`).
- Table: `token_usage`
  - Columns: (`slot`,`session_id`,`user_id`,`access`,`model_id`) PK; `slot` timestamptz (a five-minute slot), `session_id`, `org_id`, `user_id` uuid, `access` CHECK in (`pool`,`shared`,`own_subscription`,`own_key`,`platform`,`unknown`), `model_id` text (≤ 200, `''`: none known), `requests`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `cost_micro_usd` (bigint ≥ 0);
    index (`org_id`,`slot`)
  - Notes: the tokens of every session per five-minute slot, person, access kind and model (ADR-896 §8, hub migration `20261212095519_token_usage`):
    every `usage` item adds its delta, whatever served it - the slot and the person of `subscription_usage`, the access kind from the record it names (pool, the owner's primary record, a record released to the session's organization) else from the runner's `access_origin` and the session's `model_access` (`agent_hub.subscriptions.tokens`);
    `unknown` when the record it names may not serve the session (any more), or when the item says that a subscription the runner cannot name may have served the request (`subscription_unknown`, ADR-103 §1);
    the migration took the rows of `subscription_usage` over slot by slot (no cost, the session's model).
    Read per organization and span by `GET /v1/orgs/{org}/usage/hours` for the hours that are not in the day rows (ADR-2880)
    For a session of an admin's private organization, while the switch `admin_private_accesses` is on, a record released to an organization its owner is an active admin of counts as a record released to the session's organization (ADR-1907).
- Tables: `token_usage_person_day`, `token_usage_access_day` (ADR-2880, hub migration `20261226115432_usage_day`)
  - Columns: `org_id`, `user_id` or `access` (the values of `token_usage`), `minute` smallint (0 to 55 in steps of 5), `day` date, `h0` to `h23` bigint; PK (`org_id`, `minute`, `day`, `user_id`) and (`org_id`, `minute`, `day`, `access`)
  - Notes: the tokens of `token_usage` in the 24 hours from `day` 00:00 UTC plus `minute` on, written by the job `subscriptions.sum_usage_days` alone; read by `GET /v1/orgs/{org}/usage/hours`.
- Table: `token_usage_late` (ADR-2880, hub migration `20261226115432_usage_day`)
  - Columns: `id` bigint identity PK, `slot`, `org_id`, `user_id`, `access`, `tokens` bigint (a difference, also below zero); index (`org_id`, `slot`)
  - Notes: the same as `subscription_usage_late`, of `token_usage`, inserted by its trigger `token_usage_late`.
- Table: `mailbox_use`
  - Columns: `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `wgs` jsonb (non-empty array of workgroup IDs), `set_at`
  - Notes: the plaintext mirror of a mailbox's sealed release (KOR-74, hub migration 0040, ADR-099 §3), sent by the owner's client; it only decides which mailboxes a device is answered for a workgroup (`GET /v1/device/mailboxes`), the runner acts on the sealed release;
    since ADR-904 S2c it also decides, with an open `mail.find` of that workgroup, whether a device may store the next version of a mailbox whose provider sign-in rotated its refresh token (`PUT /v1/device/mailboxes/{id}`, no new column)
- Table: `mailbox_write`
  - Columns: `credential_id` PK (no foreign key: a deleted record takes nothing with it), `owner_id`, `business` boolean, `confirm` boolean, `set_at`
  - Notes: the owner's settings of the writing mail operations on one mailbox (ADR-904 stage S2a, hub migration `20261211171931_mailbox_write`; `PUT /v1/mailboxes/{id}/write`): `business` - the mailbox serves every task of a workgroup it is released to, else it is personal (decision 13);
    `confirm` - every `mail.send` waits for the owner's confirmation (decision 8, optional, E-11), held in `vault_send` (subject `mailbox`); no row: both off; replaced in place, never deleted
- Table: `personal_rules_use`
  - Columns: `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `wg_id`, `set_at`; UNIQUE (`owner_id`, `wg_id`)
  - Notes: the plaintext mirror of the workgroup sealed in a user's `personal_rules` record of one workgroup (hub migration `0075_personal_rules_per_workgroup`, ADR-478 §3), sent by the owner's client; it keeps one record per user and workgroup and decides which record a device is answered for a workgroup (`GET /v1/device/personal-rules/{owner}`), the runner acts on the sealed `wg`;
    the general record (primary) has no row
- Table: `subscription_quota`
  - Columns: `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `windows` jsonb NULL, `unreadable` bool (= `windows IS NULL`), `fetched_at`, `device_id`, `unreadable_since` timestamptz NULL, `whole_at` timestamptz NULL, `windows_at` jsonb NULL (`{window: time}`), `mark` text NULL (hub migration `20261229131500_quota_mark`),
    `shown_at` timestamptz NULL (hub migration `20270101183042_quota_shown_at`), as in `quota_snapshot`; a move carries it in both directions, and a refused row has none
  - Notes: the newest reading of each subscription record whose reading is kept with the record: every record of a further program, the primary one included, and every further record of the first program (KOR-69, hub migration 0033, ADR-090 §4; the primary record of the first program keeps `quota_snapshot`)
  - Notes: `unreadable_since` (hub migration `20261229030002_subscription_quota_unreadable_since`) is the start of the refusal and `fetched_at` its newest refused reading, by the rule named at `quota_unreadable`.
    A record that moves between its owner and an organization keeps both times in both directions (`quota_unreadable.since` and `refused_at` while its owner keeps the reading).
    A refused row from before the column has null there, and its `fetched_at` counts as the start.
    The hub before the column does not write it: when that hub, after a rollback, stores a good reading and then a refusal, the older start stays and the refusal counts from it until the next good reading.
  - Notes: `whole_at` is the time of the newest complete reading or refusal (null: only partial readings are known) and `windows_at` the time of each window, by the rule named at `quota_unreadable` (hub migration `20261229114500_quota_whole_at`); a move carries both in both directions.
    `mark` says that these times belong to `windows` and `fetched_at`, as in `quota_snapshot`; a readable row without its own mark is one whole reading of `fetched_at`.
    When a record of the first program is no primary one any more, the reading its owner kept replaces the row the record still holds from before.
  - Notes: also the newest reading of each ChatGPT subscription, the primary one included (`quota.family`, 05-runner.md §10.6; each by its record ID since the amendment of 2026-12-27 of ADR-1882)
    and of an organization's (ADR-1882 as amended on 2026-12-21: the device elected to measure the organization reports it with the organization as `owner_id`, [KONZEPT E-95](../KONZEPT.md#e-95))
- Table: `subscription_need`
  - Columns: `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `cause` CHECK in (`token_expiring`,`token_expired`,`token_refused`,`renewal_failed`,`address_unknown`,`login_incomplete`,`unreadable`),
    `blocker` NULL CHECK in (`mailbox_missing`,`human_check`,`login_failed`,`manual`), `since`, `fetched_at` (`since <= fetched_at`), `device_id`,
    `record_version` (the version the report names; always set with `login_incomplete`, and without a meaning beside any other cause: the previous hub code changes the cause of a row and leaves it);
    partial index `subscription_need_incomplete` on the rows with the cause `login_incomplete`
  - Notes: what a subscription (a further one or the primary record, of either agent program) needs before it can be measured again, as the measuring device reports it (`quota.need`, SUB-NEED, hub migration 0052, 05-runner.md §10.6a): `since` stays while the row exists, a newer reading without need removes it, it never expires; a new `blocker` notifies the owner (`subscription.attention`)
  - ADR-1892 §6e: a record with `login_incomplete` for its stored version is no subscription: it is in no list from the report on, notifies nobody, and the job `subscriptions.unfinished` removes the record once that version is 30 minutes old by the hub's time (`agent_hub.subscriptions.unfinished.LOGIN`).
    The row is written only by a report later than the record's `updated_at`, and never for a record a reading of which worked or whose ID was removed before (`row_history`); the job needs `fetched_at` more than 120 s after `updated_at`.
    A reading that worked ends the row whatever its time, and each pass of the job ends the rows that count no more.
  - ADR-1892 §6f: `unreadable` is the hub's own cause, with the blocker `manual`, for a reading the provider refused without a need of the device; `since` is the start of the refusal, and the first reading that works ends the row.
    It follows the rule named at `quota_unreadable`: a late reading that worked, from `since` or after it but before `fetched_at`, sets `since` to `fetched_at`, the only change of `since` in a row that stays.
- Table: `renewal_claim`
  - Columns: (`credential_id` → `credential` ON DELETE CASCADE, `device_id`) PK, `version`, `claimed_at`, `claim_id` uuid NULL (hub migration `20261228224638_renewal_claim_id`)
  - Notes: the newest claim of a device on the renewal of a subscription login at the provider (ADR-092 §2, hub migration `20261228114003_renewal_claim`; `POST /v1/device/renewal-claims`).
    `version` is the login the claim is for: a write that keeps the login moves it on with the record, every other one leaves it behind, which ends the claim.
    For 15 minutes no other device gets one on the record, for 24 hours none while the claim did not end; for 7 days the device may write the renewal it claimed.
    While it may, the record moves to no other owner (`409 conflict`, `in_use`, at the item of a transfer); the claim of a device that may not write for the owner any more holds no move.
    A write that says `renewed` leaves the older claims of the other devices behind as well.
    While a renewal of the record that was opened again waits (`renewal_handover.reopened`, at most 7 days from `reopened_at`), no device gets a claim and the record moves to no other owner.
    Only a copy sealed to the valid certification of its executor counts, or one whose sender may still hand the renewal over: a copy stored since `reopened_at`, or any other for 24 hours from the latest of `reopened_at`, the executor's newest entry in `platform_entry` after `executor_seq` and its newest `central_certificate`, unless a newer copy for the same executor is there.
    That does not hold once the claims prove that the record holds a later login: the device that claimed the replaced version wrote the stored one, or a claim on the stored version was given since, or a device stored a login it made as the stored version since.
    Since means after `reopened_at`, after the copy's `created_at` and after the `applied_at` of migration `20261229133000_renewal_reopened_at` in `schema_version`.
    `claim_id` is new with every claim and stays while a write moves the claim on; a return ends only the claim it names, and one without an ID, of an older runner, the row's.
    The ID (UUIDv7) has the millisecond of `claimed_at` and names the claim only while it does: a hub of a release from before the column moves `claimed_at` alone.
    A device that stored a login it made in a further record has a row of that version in the same form, which holds nobody back.
    A claim given back has the epoch as `claimed_at`; replaced in place, never deleted by the writer
- Table: `quota_unopened`
  - Columns: (`credential_id` → `credential` ON DELETE CASCADE, `device_id`) PK, `version`, `failed_at`
  - Notes: the newest version of a subscription record a device repeatedly could not open for its reading (`quota.unopened`, ADR-1027, the same migration).
    While the record has that version and for one hour, the election of `quota_poll_owners` prefers a candidate without one; replaced in place, never deleted by the writer
- Table: `subscription_account`
  - Columns: `credential_id` PK → `credential` ON DELETE CASCADE, `owner_id`, `account_ref` text NULL, `seen_at`, `source` (`upload`, `measured`)
  - `account_ref` is compared only among records of one kind: for `claude_subscription` the hex SHA-256 of `claude-account:` and the provider's account UUID, for `openai_subscription` that of `openai-account:`, the account ID, `:` and the lower-case address (ADR-1882 as amended on 2026-12-27).
  - Since ADR-818 §6 amendment 2026-12-17: an upload's naming has the hub's time of its write as `seen_at`, and a measurement that names the same account leaves it as it is; it is the only naming that makes the next upload of that account the same login (`agent_hub.subscriptions.accounts.same`).
  - Since then, against the newer naming winning below: a measurement of the account an upload named leaves that row, a measurement of another account replaces it, and an upload replaces a stored naming also when its `seen_at` is ahead of the hub's time.
  - Since 2026-12-28, for both kinds: a record other than a person's primary one makes an own login a duplicate only while its naming is of its current version (`version` 1, or `seen_at` not before the record's `updated_at`), so a logged-out record blocks nobody (`agent_hub.subscriptions.accounts.NAMED_NOW`, ADR-081 §8).
  - A measurement that names the copy it read (`quota.read_copy`) names the record only while the stored record is that copy, with the version's time as `seen_at` whatever the device's clock says; it replaces every naming but an upload's of the same account of a person's primary record.
  - One without it (an older runner) names a record that can be an organization's subscription (every one but a person's primary one, of either kind) only from one minute after a new version on, its first version at once; both also over an upload's naming of the same account.
  - A person's primary record, of either kind, knows no such minute: there the newer naming wins, and a measurement of the account its upload named leaves the upload's naming as it is.
  - A device's renewal or re-seal, a transfer and a key rotation keep the login, so `seen_at` of a naming of the current version moves on with the new version (`accounts.login_renewed`, `accounts.logins_kept`).
  - Notes: the account behind each subscription record, Claude or ChatGPT, as the uploading tool or the measuring device named it, the newer naming wins (HOT-39, hub migration 0047, ADR-081 §8): an own subscription whose account is a subscription of one of its owner's organizations is refused, skipped and marked
- Table: `subscription_transfer`
  - Columns: `id` PK, `org_id` → `org`, `started_by` → `principal`, `direction` CHECK in (`to_org`,`to_user`), `filter` (at most 200 characters), `items` (1 to 200), `done`, `failed`, `created_at`, `updated_at`; index (`org_id`, `created_at` DESC, `id` DESC)
  - Notes: a transfer job of subscriptions between a user and an organization (ADR-1892 §4, hub migration `20261221110000_subscription_transfer`): started by an admin of the organization for its own records, read by every admin; never deleted
- Table: `subscription_transfer_item`
  - Columns: (`transfer_id` → `subscription_transfer`, `credential_id`) PK, `from_owner`, `to_owner`, `state` CHECK in (`pending`,`done`,`failed`), `reason` NULL (at most 64 characters), `updated_at`, `further` bool, `further_kind` NULL CHECK in (`claude_subscription`,`openai_subscription`), set exactly while `further`; indexes (`credential_id`), (`to_owner`) WHERE `state = 'pending'`
  - Notes: its other indexes are (`credential_id`) WHERE `state = 'pending'` (migration `20261223152632_subscription_transfer_item_reservation`), (`credential_id`, `updated_at` DESC) WHERE `state = 'done'` (`20261223155634_subscription_transfer_item_last_done`) and (`to_owner`, `further_kind`) WHERE `state = 'pending' AND further` (`20261224204425_transfer_item_program`)
  - Notes: the migration `20261223194021_subscription_transfer_item_one_pending` adds the unique index `subscription_transfer_item_one_pending` on (`credential_id`) WHERE `state = 'pending'`, at most one pending item per record, after its backfill kept the newest pending item of each record and released the others (`failed`, reason `released`, counted in their jobs)
  - Notes: one record of a transfer job; the client seals the record again under the new owner's key and writes it with the item (`PUT .../items/{subscription}`), which moves the record's mirrors with it; never deleted
  - Notes: since migration `20261223172212_subscription_transfer_item_further` (ADR-1882 amendment) the trigger `subscription_transfer_item_further` marks an item of a further subscription on insert (`further`), which the bound of a start counts by its own index; the trigger `credential_ends_transfer_items` of `credential` ends the pending items of a deleted record (`failed`, reason `deleted`)
  - Notes: since migration `20261224093007_org_program_subscriptions` (ADR-1882 as amended on 2026-12-24) the mark `further` covers a further record of either program; an item of a primary record stays unmarked
  - Notes: since migration `20261224204425_transfer_item_program` (owner decision of 2026-12-24, ADR-1882) the same trigger sets `further_kind`, the agent program of the further subscription, and the bound of a start counts the pending items of one program; the backfill named the first program for every marked item
  - Notes: since 2026-12-28 a start of the hub marks every item it inserts with its program, also one that becomes the new owner's primary record, since the limit counts that one too; the trigger still decides for an insert that names no mark
  - Notes: `done_seq` integer NULL, set for every `done` item (migration `20261223200001_transfer_login_replay_order`, ADR-1882 amendment): the trigger `subscription_transfer_item_done_seq` numbers a record's done moves 1, 2, 3, ... under both owners' locks, UNIQUE (`credential_id`, `done_seq`) WHERE `state = 'done'`; the way back reads the highest one.
  - Notes: the trigger `subscription_transfer_item_login_open` (the same migration) refuses an item of an `openai_subscription` record that becomes `done` while its `from_owner` has an active `program.login`, bound or not since migration `20261223233051_transfer_login_open_any` (constraint name `subscription_transfer_item_login_open`, `check_violation`), for every writer, not during a restore.
- Table: `org_rotation_record`
  - Columns: (`org_id` → `org`, `user_id`, `rotation_id`, `credential_id`) PK, `kind`, `version`, `epoch`, `header_text`, `ct`, `sig`, `author_key`, `created_at`; writer grants SELECT, INSERT, DELETE
  - Notes: the records of a rotation of an organization's credential key uploaded in parts (ADR-1882, hub migration `20261225014115_org_rotation_record`), sealed as `credential` stores them; each was checked under `author_key`, the author's signing key then.
    `user_id` is the admin, also when the admin's own agent uploaded the record.
    The end of the rotation copies them into `credential`; a row is never changed, `credential_id` has no foreign key
  - Notes: the job `subscriptions.prune_rotations` removes the rows of a reached epoch and those older than an hour; the person's next rotation removes the former upload
- Table: `subscription_failure`
  - Columns: `credential_id` PK → `credential` (deleted with it), `owner_id`, `cause` CHECK in (`rate_limited`,`unreachable`,`provider_error`,`invalid_answer`,`no_windows`,`unopened`,`no_login`,`no_device`), `failed_at`, `device_id` NULL (null: the hub's own `no_device`)
  - Notes: why the newest measurement of a subscription gave no reading (ADR-1892 §6d, hub migration `20261227143500_subscription_failure`); replaced by a newer failure, ended by the next reading, earlier rows in `row_history`.
    A subscription is listed only with a row here or a reading (`agent_hub.subscriptions.outcomes.HAS_OUTCOME`); the job `subscriptions.outcomes` writes `no_device` for a record without either two minutes after its last change
- Table: `subscription_address` [AO]
  - Columns: `id` PK (identity), `record_id` (the `credential` it belongs to, no foreign key), `org_id`, `epoch` NULL (at least 1), `sealed` NULL (exactly 496 characters), `reason` CHECK in (`written`,`login`), `author_id` NULL, `written_at`; `sealed`, `epoch` and `author_id` are set exactly when `reason = 'written'`; index (`record_id`, `org_id`, `id` DESC)
  - Notes: the e-mail address of a subscription sealed for the members of one organization (ADR-1892 §6c, 04-crypto.md §4.4d, hub migration `20261223200000_subscription_address`); the current address of a record in an organization is its row with the highest `id`;
    a login with a new account appends a row without `sealed` (`reason` `login`) for each organization it brings no address for, where the subscription is then in no list; never changed or deleted
  - Notes: migration `20261224090137_subscription_address_head` adds `record_version` NULL (at least 1: the record version the writer opened) and the reason `absent` (written until ADR-1892 §6e only: a row without `sealed`), and the trigger `subscription_address_head` (after insert, enabled always) that keeps `subscription_address_head`
- Table: `subscription_address_head`
  - Columns: `record_id`, `org_id`, `history_id` (the `subscription_address` row it holds), `epoch` NULL, `sealed` NULL (exactly 496 characters), `reason` CHECK in (`written`,`login`,`absent`), `record_version` NULL, `written_at`; PK (`record_id`, `org_id`); `sealed` and `epoch` are set exactly when `reason = 'written'`
  - Notes: the current row of `subscription_address` per record and organization (ADR-1892 §6c, hub migration `20261224090137_subscription_address_head`), written only by the insert trigger of that table, which replaces a row only with a newer one (`history_id`)
  - Notes: every read of the current addresses and the clear of a login probe its primary key; no export carries it, a restore fills it again from the restored rows
- Table: `quota_limit`
  - Columns: `owner_id` PK, `at`, `until` NULL, `readable` bool, `device_id`, `fetched_at`
  - Notes: the latest observed limit of an owner's own subscription (`quota.limited`, ADR-081 §6, KOR-50)
    When the primary record it is about becomes a further one or leaves its owner, a limit that holds goes with it as an `exhausted` mark of `access_limit` under the record's ID, and the row ends (`until`).
    It ends as well when another record comes back as the primary one (`subscriptions.store.carry`, `carry_back`).
- Table: `operator_quota`
  - Columns: `device_id` PK, `at`, `snapshot` jsonb (array), `received_at`
  - Notes: empty since the hub migration `20261227165119_no_token_files`: a token file is no subscription any more, and the hub drops the item `operator_quota` (ADR-538 §5a); its last rows are in `row_history`, and the table stays for a rollback to the hub code before
- Table: `subscription_sample`
  - Columns: (`credential_id` → `credential` ON DELETE CASCADE, `bucket`) PK, `owner_id`, `at` (`bucket <= at`), `reading` jsonb, `state` jsonb, `fable_state` jsonb; indexes (`owner_id`, `bucket`), (`bucket`)
  - Notes: the course of the readings of every Claude subscription record, primary and further (SUB-HISTORY, hub migration 0062_subscription_history, ADR-091 §3c): per 5-minute bucket of the measurement time the newest measurement – the reading and the states as `GET /v1/me/subscriptions` gives them at its time;
    read for 90 days (job `subscriptions.prune_history`, which since E-66 keeps the older samples in `row_history`, §2.10; the newest sample of each record stays whatever its age); the hub writes the prepared rows of the chart "net free" of `GET /v1/me/subscriptions/summary` from it, in the same transaction (`subscription_course`, `subscription_newest`; ADR-091 §3e, ADR-2721, ADR-3046)
  - Notes: also the samples of an owner's own `openai_subscription` login and of an organization's (ADR-1882 as amended on 2026-12-21; its owner the organization), under that record, written after each `quota.family` (`history.record_family_reading`, for a named record `history.record_program_reading`, 05-runner.md §10.6)
    with the states of a further subscription and the limits of the record's own access keys
- Table: `operator_sample`
  - Columns: (`device_id`, `label`, `bucket`) PK, `at` (`bucket <= at`), `entry` jsonb; index (`bucket`)
  - Notes: history: the samples of the token files of the platform devices from before 2026-12-27 (SUB-HISTORY, hub migration 0062_subscription_history); written and read by nothing since then (ADR-538 §5a);
    the job `subscriptions.prune_history` moves them to `row_history` (§2.10) after 90 days, the newest sample of a file included
- Table: `subscription_course`
  - Columns: (`credential_id` → `credential` ON DELETE CASCADE, `step` CHECK in (300, 1800, 7200, 21600), `owner_id`) PK, `since` (on the grid of `step`), `at` timestamptz[], `general` double precision[], `fable` double precision[]; the arrays have the same length, the first and the last `at` are not null
  - Notes: per record, owner and step length the steps of the course packed into one row (hub migration `20261226203500_subscription_course`, ADR-3046): element `k` is the step that starts at `since + (k - 1) * step`, with the figure of the owner's newest sample before the step's end (`at` null: no value);
    from the oldest step the length keeps up to the step that holds the newest sample; written with the sample (an element takes only a sample that is not older, `hub.course_merge`), for the samples kept before by the job `subscriptions.fill_steps`; derived, no history
- Table: `operator_course`
  - Columns: (`device_id`, `label`, `step`) PK, `since`, `at`, `read` boolean[], `general`, `fable` as `subscription_course`
  - Notes: formerly the same per token file of a platform device; empty since the hub migration `20261227165119_no_token_files` and used by no code (ADR-538 §5a), kept for a rollback
- Table: `subscription_step`
  - Columns: (`credential_id` → `credential` ON DELETE CASCADE, `step` CHECK in (300, 1800, 7200, 21600), `ts`, `owner_id`) PK, `at`, `general` NULL, `fable` NULL
  - Notes: the steps of the course one row per step (hub migration `20261224091001_subscription_step`); empty since `20261226203500_subscription_course` moved its rows into `subscription_course`, kept so the previous hub code still starts on the schema; no code of the hub reads or writes it
- Table: `operator_step`
  - Columns: (`device_id`, `label`, `step`, `ts`) PK, `at`, `read` bool, `general` NULL, `fable` NULL
  - Notes: formerly the same per token file; empty since `20261226203500_subscription_course`, and emptied again by `20261227165119_no_token_files`
- Table: `subscription_newest`
  - Columns: (`credential_id` → `credential` ON DELETE CASCADE, `owner_id`) PK, `at`, `starts` timestamptz[], `general` double precision[], `fable` double precision[]; the three arrays have the same length, `starts` begins with `at`
  - Notes: the figures the owner's newest sample of the record gives from its time on (hub migration `20261224221700_subscription_newest`, ADR-2721): from `starts[i]` until the next one `general[i]`, with the switch "Fable" on `fable[i]` (null: no figure); every step of the course after that sample reads them; written with the sample, only by one that is not older; derived, no history.
    The job `subscriptions.check_newest` checks these rows against the stored samples once after each start of the hub and removes those of a pair without any sample.
- Table: `subscription_overview`
  - Columns: `user_id` PK, `org_ids` uuid[], `releases` jsonb null, `tenths` integer[10], `paused` text[] of `low`, `normal`, `high`, `lowest_free_percent` 0-100 null, `low_runs_again_at` null, `zone`, `day` date, `tokens` jsonb, `tokens_prepared` bool, `computed_at`
  - Notes: the figures of a person's subscriptions a small view shows (hub migration `20261230190000_subscription_overview`, KONZEPT E-101, ADR-4570), one row per active human member of an organization, made for the organizations `org_ids`.
    The job `subscriptions.overview` alone writes it, every 60 s per person (`agent_hub.subscriptions.overview`); `overview` of `GET /v1/me/subscriptions/summary` shows it as it is while it is younger than five minutes and `org_ids` are still the person's organizations.
    Derived, no history, in no export; the job's first passes fill it again.
- Table: `ops_item`
  - Columns: `key` PK (1-128 characters), `kind`, `ref` null, `name` null (1-200 characters), `state`, `colour` in `green`, `yellow`, `red`, `grey`, `value` jsonb object, `measured_at` null, `stale_at` null, `changed_at`, `rank` smallint generated from the colour (red 0, yellow 1, grey 2, green 3); writer grants SELECT, INSERT, UPDATE, DELETE
  - Notes: the state of every item of the operations page (hub migration `20261231113500_ops_item`, KONZEPT E-101, ADR-4753), one row per item and the row `summary` with the number of items per colour; the row contract is in [08-monitoring.md](08-monitoring.md) §8.
    A CHECK refuses a green, yellow or red row without a measurement and a later end of it, so missing data is always grey.
    `kind` and `state` are bound by their form alone, so a further writer needs no migration for a new kind.
    Every writer writes through `agent_hub.ops.store.write`; the jobs `ops.collect` and `ops.log_access` write what the hub itself knows, `ops.sources` one row per live source of `ops_source` from `ops_report`, `ops.alerts` one row per firing series of `alert_state` and one for the evaluation itself, `GET /v1/platform/operations` and its search read it.
    Derived, in no export; the row of an item that is gone is removed, and the jobs' next passes fill the table again.
    What the rows are derived from keeps its own history; whether the log store answers the hub stands only here, so each change of it is the audit row `ops.log_access`.
- Table: `alert_state`
  - Columns: (`rule`, `labels` jsonb) PK, `state` in `ok`, `pending`, `firing`, `no_data`, `rank` 0-4, `listed` bool, `since`, `value` null, `reason` null, `evaluated_at`, `stale_at`
  - Notes: the platform's alert rules as the hub evaluated them last (ADR-4754): one row per rule with the labels `{}` and one per series of a rule that was ever not in order; `listed` marks the rows `GET /v1/platform/alerts` shows and `rank` their place.
    The job `alerts.evaluate` writes it every 60 s, and `alerts.connections` the rows of the rule `agent-runner-hub-disconnected` with each change of a connection; from `stale_at` on a row counts as unknown.
    A label `device` holds the ID of a device, never its name.
    Derived, in no export.
  - History trigger `alert_state_history` (hub migration `20270101001040_alert_state_history`, E-66): when a row that fired changes its state, its old `state` and `since` are kept in `row_history` with its rule and labels: the period in which it fired, from `since` until the time of that row; selected by nobody (`none`), so no export carries it.
    The end is never before `since`: the trigger `row_history_alert_end` (hub migration `20270101172500_alert_period_end`) takes the later of the two, for the history rows of this table alone.
    The job stores the row of a period that is over in order first, so both columns are kept whatever follows; where another firing period takes its place, the new `since` is the time of the kept row, or that of the evaluation when it is later.
- Table: `alert_input`
  - Columns: (`metric`, `at`, `labels` jsonb) PK, `value` double precision
  - Notes: the measured values the rules of `alert_state` compare over time (ADR-4754), one per series and evaluation; the same job removes those older than the longest window of their metric (ten minutes to a day).
- Table: `operator_newest`
  - Columns: (`device_id`, `label`, `read` bool) PK, `at`, `starts`, `general`, `fable` as `subscription_newest`
  - Notes: formerly the same per token file of a platform device; empty since `20261227165119_no_token_files` and used by no code (ADR-538 §5a), kept for a rollback
- Table: `dfx_issuer`
  - Columns: `device_id` PK, `announced_at`
  - Notes: platform devices that announced a management key (`dfx_key_state`, ADR-081 §7); target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62), P3): only central executors announce it, never a runner device
- Table: `central_secret`
  - Columns: PK (`id`, `version`, `device_id`), `kind` (`platform_model_key`, `platform_management_key`, `operator_subscription`, `registry_token`, `github_app`), `name`, `created_at`, `sealed` bytea, `sig` bytea (64 bytes), `stored_at`; writer grants SELECT, INSERT (hub migration `20261212130514_central_secrets`)
  - Kinds of the image builds: `registry_token` and `github_app` (ADR-538 §4c, hub migration `20261216102453_central_build_records`)
  - Notes: the operator's secrets sealed to the central executors (ADR-538 §5; 04-crypto.md §4.15e): one row per version and recipient, ciphertext only, signed by the root; appended, never changed or deleted (E-66); the newest version of a secret counts (`agent_hub.central.secrets`)
- Table: `build_rule`
  - Columns: PK (`id`, `version`), `label`, `removed` boolean (true: the version that ends the rule), `rule` jsonb (null exactly when `removed`), `created_at`, `sig` bytea (64 bytes), `stored_at`; index `build_rule_label` (`label`, `version` DESC); writer grants SELECT, INSERT (hub migration `20261216102453_central_build_records`)
  - Notes: the operator's build rules of the image builds (ADR-538 §4c; 04-crypto.md §4.15i), in clear because the hub schedules the builds (E-88), each version signed by the root; appended, never changed or deleted (E-66); the newest version of a rule counts (`agent_hub.central.build_rules`)
  - Label: a label belongs to one ID for good - the hub refuses a version whose label a version of another ID ever carried (`label_taken`, read through `build_rule_label`) and a version that renames its ID's rule (`label_changed`), so a removed rule comes back under its own ID
- Table: `central_build`
  - Columns: PK (`id`, `seq`), `rule_id`, `version`, `label`, `image`, `head` (40 hex), `state` (`waiting`, `judge`, `fetch`, `placing`, `building`, `upload`, `publish`, `superseded`, `published`, `retagged`, `unchanged`, `failed`, `error`), `reason` NULL, `executor_id` NULL, `device_id` NULL, `placements` (0-4), `retries` (0-5), `size` NULL, `sha256` NULL, `at`, `n` bigserial UNIQUE;
    index `central_build_rule` (`rule_id`, `n` DESC); writer grants SELECT, INSERT (hub migration `20261216134418_central_builds`)
  - Columns `digest` (`sha256:<64 hex>`) and `tag` NULL, both or neither: the signed digest and the revision tag the row `published` of an external image rule names (migration `20261218133619_central_build_external`).
  - Index `central_build_published` (`rule_id`, `n` DESC) WHERE `state` = 'published' AND `digest` IS NOT NULL: the newest published image of every external rule (`agent_hub.centralbuilds.store.PUBLISHED_ROWS`), same migration.
  - Index `central_build_device` (`device_id`, `id`, `seq`) WHERE `state` IN ('building', 'upload'): the rows of the builds that run on a device, for the occupancy count of every placement (`agent_hub.scheduler.occupancy.COUNTS`, ADR-1452); built concurrently, hub migration `20261216220500_central_build_device`
  - Notes: the central image builds of the build rules (ADR-538 §4c points 2 and 3): one row per state of a build (one head of one rule), appended, never changed or deleted (E-66); the newest row of a rule is the state of its newest build (`agent_hub.centralbuilds.store.NEWEST`); every row writes the audit row `central_build.state`
- Table: `central_build_read`
  - Columns: PK `id` bigserial, `rule_id`, `head` NULL, `failure` NULL (GitHub's code), `failure_text` NULL (GitHub's message, at most 200 characters), `status` NULL (GitHub's HTTP status, 100-599), `quota_remaining` NULL, `quota_limit` NULL, `quota_reset` NULL (the App account's quota as the read left it), `at`;
    exactly one of `head` and `failure`; index `central_build_read_rule` (`rule_id`, `id` DESC); writer grants SELECT, INSERT (hub migration `20261216134418_central_builds`)
  - Notes: what the hub's read of a rule's branch gave when it differs from the newest row of the rule - the head, or GitHub's code, message and HTTP status with the App account's quota (`not_found` for a branch that does not exist, `not_configured` without the hub's read App, `rate_limited` while the quota is spent) -
    so a rule is shown with GitHub's error once until it changes (ADR-538 §4c point 2, ADR-1316 §4); a change of the quota alone writes no row, and the audit row `central_build.read` carries the code, the status and the quota but not the message
- Table: `relay_key`
  - Columns: PK `id` bigserial, `session_id` → `session`, `device_id`, `boot_key` bytea (32 bytes), `reported_at`; writer grants SELECT, INSERT (hub migration `20261212130513_relay_grants`)
  - Notes: the public boot keys runners reported for their sessions (outbox item `relay_key`, ADR-538 §3a): appended, never changed or deleted (E-66); the newest row of a session counts (`agent_hub.central.relay`)
- Table: `central_channel`
  - Columns: PK `id` bigserial, `executor_id` (no foreign key, like `central_certificate`), `url` (`https`, printable ASCII, at most 2048 characters), `reported_at`; index (`executor_id`, `id` DESC); writer grants SELECT, INSERT (hub migration `20261216122457_central_channel`)
  - Notes: the URLs of the central executors' archive channels (outbox item `central_channel`, accepted only from a valid central executor; 03-api.md §4.16a and §6.1): routing metadata, appended, never changed or deleted (E-66); the newest row per executor counts and is named as `channel` in the answer of `central-checks/route` and in `central.transfers`
    Hub-wide like the certificates: every org export carries it completely (its rule in `src/agent_hub/backup/tables.py`).
- Table: `central_route`
  - Columns: PK `id` bigserial, `operation_id`, `session_id`, `device_id` (the session's device that asked), `type`, `executor_id`, `executor_seq` bigint ≥ 0 (the executor's certification the guest seals to), `routed_at`; index (`operation_id`, `id` DESC); writer grants SELECT, INSERT (hub migration `20261216020141_central_transfer`)
  - Notes: the central executor the hub named for an operation's pre-check (`POST /v1/device/central-checks/route`, ADR-538 §4b, `agent_hub.central.transfers`): appended, never changed or deleted (E-66); a new route of the same operation is a new row, and the newest row counts.
- Table: `central_transfer`
  - Columns: PK `id` bigserial, `operation_id`, `session_id`, `step` (`came`, `taken`, `redeliver`), `kind` NULL (`params`, `check`, `gitstate`, `result`, `result_gone`; NULL exactly for `redeliver`),
    `device_id` (the session's device: the sender of `params`, the receiver of every other kind, the requester of a re-delivery), `executor_id`, `boot_key` bytea(32) NULL and `boot_sig` bytea(64) NULL (exactly for `redeliver`), `at`;
    index (`operation_id`, `id`); writer grants SELECT, INSERT (hub migration `20261216020141_central_transfer`);
    partial indexes (`executor_id`, `at`, `id`) for `came` of `params` and for `redeliver`, and (`device_id`, `at`, `id`) for `came` of every other kind, for the lists of `central` `api` 3 (hub migration `20261216122457_central_channel`)
  - Notes: the hub's record of the transfer relay of a handed-over operation (03-api.md §4.16a): every value that came into the relay, every value a receiver took and every request for re-delivery, metadata only - no item, no seal, no size.
    `peek` answers `pending`, `lost` and `gone` from it, also after a restart of the hub, which loses what the relay held in memory; appended, never changed or deleted (E-66).
- Table: `relay_grant`
  - Columns: PK `grant_id`, `session_id` → `session`, `executor_id`, `boot_key` bytea (32 bytes), `sealed` bytea (48-3072 bytes), `created_at`; writer grants SELECT, INSERT (hub migration `20261212130513_relay_grants`)
  - Notes: the session grants of the central model relay a central executor issued (`POST /v1/device/relay-grants`): ciphertext sealed to the boot key (04-crypto.md §4.15d) that the hub cannot open; appended, never changed or deleted; the newest row of a session and key counts
- Table: `run_relay_ask` ([ADR-2970](../adr/2970-a-test-run-gets-model-access-through-a-grant-of-its-own.md), hub migration `20261226141210_run_relay`)
  - Columns: PK `operation_id`, `session_id` → `session`, `models` text[] (1 to 4), `max_tokens` bigint (1 to 20,000,000), `created_at`; writer grants SELECT, INSERT
  - Notes: the model access a placed test run asked for, in clear from its first ticket and bound to the operation; appended, never changed or deleted (E-66).
- Table: `run_relay_key` (same migration)
  - Columns: PK `placement_id` → `run_placement`, `session_id` → `session`, `run_key` bytea (32 bytes), `reported_at`; writer grants SELECT, INSERT
  - Notes: the public key the VM of an attempt made for its grant, one per attempt, named by the attempt's target; appended, never changed or deleted.
- Table: `run_relay_grant` (same migration)
  - Columns: PK `placement_id` → `run_relay_key`, `grant_id` unique, `session_id` → `session`, `executor_id`, `sealed` bytea (48-3072 bytes), `created_at`; writer grants SELECT, INSERT
  - Notes: the grant a central executor issued for the attempt (`POST /v1/device/run-relay-grants`), ciphertext the hub cannot open; one per attempt for good.
    Each of the three goes with its session's organization in a backup.
- Table: `central_certificate`
  - Columns: PK (`device_id`, `seq`), `seq` bigint ≥ 0, `sig` bytea (64 bytes), `created_at`; writer grants SELECT, INSERT (hub migration `20261210111730_central_executor`)
  - Notes: the root-signed central certificates of central executors (ADR-538 §1, step P1; 04-crypto.md §4.15a): every certificate is kept, one row per device and `seq`, nothing is changed or deleted (E-66); only the newest of a device (its highest `seq`) counts, a certificate with a higher `seq` takes the place of the older ones;
    it is valid while the device's certification in the verified platform log lies at or before `seq` and has not ended (`agent_hub.central.store`); hub-wide, every org export carries it completely.
    In the split form of a backup the hub-wide file carries it once.
- Table: `renewal_handover`
  - Columns: `id` PK, `device_id` (the sender), `executor_id`, `executor_seq` bigint ≥ 0 (the `platform_seq` of the executor's certification whose keys the copy is sealed to), `subscription_id`, `owner_id`, `base_version` bigint ≥ 0, `sealed` bytea (48 to 196608 bytes), `sig` bytea (64 bytes), `created_at`, `confirmed_at` NULL, `confirmed_by` NULL, `outcome` NULL (`written`, `gone`, `superseded`,
    `refused`; the three set together); UNIQUE (`device_id`, `subscription_id`, `base_version`, `executor_id`, `executor_seq`); index (`executor_id`, `executor_seq`, `created_at`) WHERE `confirmed_at` IS NULL; writer grants SELECT, INSERT, UPDATE (hub migration `20261211140635_renewal_handover`)
  - Columns since hub migration `20261229075000_renewal_generation`: `kind` text NULL (the subscription kind of the record at the hand-over), `generation` text NULL (64 lower-case hexadecimal digits), `generation_sig` bytea NULL (64 bytes; set together with `generation`).
    The unique constraint is now `renewal_handover_once` UNIQUE NULLS NOT DISTINCT (`device_id`, `subscription_id`, `base_version`, `generation`, `executor_id`, `executor_seq`).
    A row without `generation` comes from an older runner or from before the migration, which filled `kind` from the present record of the ID or its history.
    `kind` is NULL where neither names one, and where a record of the same ID and the other kind was deleted before.
    Since pull request #4309 a hand-over whose generation is the one of the present record always stores that record's kind, and a row without a kind gets it with the next hand-over that knows it.
  - Column since hub migration `20261229090300_renewal_proof`: `confirmed_generation` text NULL (64 lower-case hexadecimal digits), the generation a confirmation names.
    The trigger `renewal_handover_proof` (BEFORE UPDATE, per row) skips an update that confirms a row with a `generation` and does not name exactly that one, so a confirmation of the hub code from before the generations ends no such row, also after a rollback.
    A row without `generation` is confirmed as before.
    The migration opened again, once, every row with a `generation` that was confirmed as `written`, `gone` or `superseded` while another generation of the same sender, record and version had a row, because nothing tells which of them that confirmation meant; `hub.row_history` keeps what those rows held.
    Hub migration `20261229104700_renewal_reopened_ended` ended those of them again that were still open, but for two cases: the present record of the ID has the row's `generation`; or it is at `base_version` + 1, the version it replaced has that `generation` in `hub.row_history`, and the ID was not removed since.
    Each got its former confirmation back from `hub.row_history`, with its own `generation` as `confirmed_generation`; `hub.row_history` keeps that change as well.
    The number of writes proved to be the wrong rule, so the next migration took its place.
  - Column since hub migration `20261229123000_renewal_reopened`: `reopened` boolean NOT NULL DEFAULT false, a renewal that is open again although it holds a confirmation (CHECK: only with `confirmed_at` and `generation`; partial index (`executor_id`, `executor_seq`, `created_at`) WHERE `reopened`).
    The hub takes a row for open when `confirmed_at` is NULL or `reopened` is true, and its confirmation takes the place of the former one and sets `reopened` to false.
    Hub code from before the column reads `confirmed_at` alone, so it takes such a row for confirmed and lists it to nobody, also after a rollback.
  - Column since hub migration `20261229133000_renewal_reopened_at`: `reopened_at` timestamptz NULL, when the renewal was opened again, on every copy of it (CHECK: `reopened` only with it).
    Nothing clears it: `reopened` says whether the row is open, `reopened_at` that the renewal was ever opened again, so also after its end or a refusal only an executor that announced `central.renewal_freshness` is listed it or gets a copy.
    The trigger `renewal_handover_reopened` (BEFORE INSERT, per row) stores no copy of a renewal that ended (`written`, `gone`, `superseded`), gives a copy of a renewal opened again `reopened`, `reopened_at` and the former confirmation of its sibling, and stores every other one as it is, whichever hub code asks.
    Since hub migration `20261229170000_renewal_settled` this holds for a copy without a `generation` as well, unless a record of its ID was removed: then nobody can tell which login it means, and it is stored.
    Before it looks for the end it takes an advisory lock of the transaction on `device_id`, `subscription_id` and `base_version`, and it locks no row.
    The trigger `renewal_handover_settled` (AFTER UPDATE, per row, for a confirmation that ends the renewal) takes the same lock and gives the same end to every open copy of the renewal that the confirmation did not see, with the same exception.
    So no copy is left open beside the end of its renewal, also when the first copies are stored at the same time or the hub code of before confirms with one statement.
    Since pull request #4434 the confirmation of the hub code follows the same exception: without a `generation` it ends only the copy it addresses once a record of the ID was removed.
    One order of the locks holds: the rows of a renewal, then this lock; a hand-over waits for no row once it stored a copy.
    That migration gave the open copies left before the end of their sibling (`hub.row_history` keeps what they held).
    During a restore (`agent_hub.restoring`) the trigger `renewal_handover_reopened` stores every row as exported.
    Hub migration `20261229133000_renewal_reopened_at` set `reopened_at` on the copies `20261229123000_renewal_reopened` marked and on their siblings, gave an open copy of a renewal that had ended the end of its sibling, and marked an open one of a renewal opened again.
    It ended every marked copy whose record is gone or whose ID was removed since, with the confirmation it held, or as `gone` where that was a refusal; `hub.row_history` keeps what they held.
    The migration marked what `20261229090300_renewal_proof` opened and was still open, and what `20261229104700_renewal_reopened_ended` had ended, unless the record is gone, its ID was removed since or a copy of the same renewal was properly confirmed; `hub.row_history` keeps what the rows held.
    The trigger `renewal_handover_reopened` (BEFORE INSERT, per row) gives a new copy of a marked renewal the mark and the former confirmation of its sibling, whichever hub code stores it.
  - Notes: the pending renewals of further subscriptions that runner devices handed to a central executor (ADR-538 §6, step P2; 03-api.md §4.16a, 04-crypto.md §4.15c):
    one row per sender, record, replaced version, executor and certification of the executor with the two sealed records sealed to that executor's device key (ciphertext only) and the sender's signature, so an executor certified again under the same device ID gets a new copy;
    the executor that wrote the renewal confirms every open row of the same sender, record and version once, a refusal closes only the refusing executor's copy; nothing is deleted (E-66); hub-wide, every org export carries it completely.
    In the split form of a backup the hub-wide file carries it once.
- Table: `minted_handover`
  - Columns: `id` PK, `device_id` (the sender), `executor_id`, `executor_seq` bigint ≥ 0 (as in `renewal_handover`), `owner_id`, `ref` text (64 lower-case hex digits, 04-crypto.md §4.15h), `sealed` bytea (48 to 4096 bytes), `sig` bytea (64 bytes), `created_at`, `confirmed_at` NULL, `confirmed_by` NULL, `outcome` NULL (`kept`, `refused`; the three set together);
    UNIQUE (`device_id`, `owner_id`, `ref`, `executor_id`, `executor_seq`); index (`executor_id`, `executor_seq`, `created_at`) WHERE `confirmed_at` IS NULL; writer grants SELECT, INSERT, UPDATE (hub migration `20261215193222_minted_handover`)
  - Notes: the hashes of the GitHub tokens runner devices minted and handed to a central executor (ADR-538 §6 and §7 item 5, step P4; 03-api.md §4.16a): one row per sender, owner, reference, executor and certification of the executor with the hash sealed to that executor's device key (ciphertext only) and the sender's signature.
    Each executor confirms only its own copy once; nothing is deleted (E-66); hub-wide, every org export carries it completely.
    In the split form of a backup the hub-wide file carries it once.
- Table: `dfx_key`
  - Columns: `request_id` PK, `org_id`, `device_id`, `requested_at`, `issuer_device_id` NULL, `key_ref` NULL UNIQUE, `envelope` NULL (ciphertext to the org device), `issued_at` NULL, `booked_micro_usd` bigint ≥ 0, `booked_at` NULL, `revoked_at` NULL, `closed_at` NULL
  - Notes: one live key per org device and organization; the highest cumulative provider spend booked (`12-billing.md` §3)
- Table: `dfx_key_cost`
  - Columns: (`device_id`,`session_id`) PK, `org_id`, `cost_micro_usd`
  - Notes: provider cost the sessions of an org device reported on its key since the last booking (weights of the split)
- Table: `ui_health_daily`
  - Columns: (`day` date,`version`,`view`) PK; `reports`, `blocks`, `blocked_ms` bigint; `max_bucket` smallint
  - Notes: anonymous UI health counters of the web clients (`POST /v1/telemetry/ui`, ADR-086 §5, KOR-35): per UTC day, client version and view type (closed list `contracts/enums/ui-views.json`); no user, org, device, address or object ID; only the version the hub serves by name, others count as `other`; kept (E-66;
    the former 90-day purge job is removed, and the trigger `ui_health_daily_kept` turns a delete into nothing); hub-wide (`08-monitoring.md` §6.1), so every org export carries all rows.
    In the split form of a backup the hub-wide file carries them once.
    Since `20261219013056_ui_health_slot` the hub adds no row here (the previous hub code does); its rows count with those of `ui_health_slot`.
- Table: `ui_health_slot`
  - Columns: (`day` date,`version`,`view`,`slot` smallint 0..7) PK; `reports`, `blocks`, `blocked_ms` bigint; `max_bucket` smallint
  - Notes: the counters of `ui_health_daily` in 8 slots per day, version and view (hub migration `20261219013056_ui_health_slot`, ADR-1191).
    A report adds to the first slot whose transaction-scoped advisory lock (`0x75695F73`, the slot) it gets without waiting, so up to 8 reports at once never wait for another report's commit.
    With all 8 taken a report adds to the slot of its backend's process ID and waits for the reports that hold that slot's rows until their commits.
    The read sums the slots and the rows of `ui_health_daily`.
    Kept like `ui_health_daily` (E-66, the trigger `ui_health_slot_kept`), hub-wide, and in every org export complete.

CPU health (CPU-HEALTH, hub migration `20261210090918_cpu_health`): `metric_sample` also holds, for a workgroup VM and
a work VM, what the runner measured inside the guest - `cpu_busy_ratio` (real, 0..1), for a work VM
`cpu_job_busy_ratio` (real, 0..1: the busy share of its job limit, vCPUs - 1), `cpu_psi_some_avg10` (real, percent
0..100), `cpu_psi_some_total_usec` (counter), `load1` (real) and `cpu_probe` (`ok`, `unavailable`: no value at all;
NULL for the other kinds and older runners).
`metric_rollup` keeps the CPU gauges as avg/max and the stall time as
the newest value.
The same migration
makes the memory inside a VM or work VM (`0072_sample_vm_values`, `08-monitoring.md` §1.1) a series with the rollups'
90 days: `metric_rollup` keeps `guest_mem_total_bytes`, `guest_mem_available_bytes`, `swap_total_bytes` (bigint) and
`mem_psi_{some,full}_avg{10,60}` (real, percent 0..100) as `_avg`/`_max` and `oom_kills` as the newest value; the
reserve, `mem_state` and `mem_alarms` stay in the raw samples only (judgements of one sample, no series).

`job_memory` (JOB-TIMELINE, same migration; (`device_id`, `job_id`) PK; `run_id` `tr-…` NULL, `workvm_id`,
`session_id`, `started_at`, `ended_at`, `interval_ms`, `step_ms`, `peak_bytes` NULL, `oom_kills` NULL, `samples` jsonb
`[[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]]` with the memory pressures in
percent 0..100, `received_at`, `disk` jsonb NULL `{flushes, writes, slow_seconds, stall_ms, stall_at_ms}` with `flushes` and `writes` =
`{count, total_ms, slowest_ms, slowest_at_ms}`, JOB-DISK, `20261226224500_job_disk`) is the memory and CPU timeline of one
ended job of a work VM with what its disks did meanwhile, kept (E-66: the writer
may only read and insert; 08-monitoring.md section 4.1).

### 2.9 Audit and read log

- Table: `audit` [AO]
  - Columns: `seq` bigint PK (gapless, assigned under advisory lock `742180101`), `at`, `actor_id` NULL, `actor_kind` CHECK in (`user`,`device`,`session`,`hub`,`operator`,`anonymous`,`main_agent`,`subagent`) (`session` is no longer written;
    `main_agent`/`subagent`: ADR-095 §4), `action` text, `result` CHECK in (`ok`,`denied`,`rejected`,`duplicate`,`failed`), `org_id`, `wg_id`, `task_id`, `session_id`, `device_id`, `target_kind`, `target_id`, `detail` jsonb, `event_id` NULL, `prev_hash` text, `hash` text, `agent_id` NULL (KOR-24: the agent whose request wrote the row;
    part of the hashed row only when set), `on_behalf_of` NULL (KOR-52: the person a `main_agent`/`subagent` actor acted for; part of the hashed row only when set)
  - Notes: `hash = sha256_hex("agent-audit-v1\n" ‖ seq ‖ "\n" ‖ canonical(row without hash fields) ‖ "\n" ‖ (prev_hash or "-"))`
    `hash` has no unique constraint and no index since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md): the hashed text holds `seq`, the primary key, and no read looks a row up by its hash.
    The partial index `audit_session_action` (`session_id`, `action`, `at`) holds the rows of the actions `session.prompt_refused`, `session.control`, `task.moved` and `task.queue_wait`.
    The prompt routing and the checks around it read these rows by session through it (`agent_hub.sessions.prompts`, `.failover`, `.retry`, `agent_hub.capacity.marks`), never a session's other audit rows.
    The partial index `audit_link_outcome` (`task_id`, `target_id`) holds the rows `pr.outcome` (`agent_hub.tasks.completion`).
    Migration `20261214164819_routing_indexes` built it as `audit_pr_outcome`, and migration `20261215201500_audit_link_outcome` builds it again as `audit_link_outcome` and drops the old one, because no name of the hub names a pull request (KOR-33).
    The partial index `audit_task_action` (`task_id`, `action`, `seq`) holds the rows `task.placement`, of which the newest names who stored a task's device (`agent_hub.scheduler.load.task_pin`), and `task.queue_wait`, read once per task and outcome (`agent_hub.capacity.stuck.record`).
    All three are built concurrently (migration `20261214164819_routing_indexes`).
    The partial index `audit_task_driver` (`task_id`, `action`, `at`, `seq`) holds the rows `task.mode_driver` and `github.quota_wait`, which the figures of the pull request process read by task and period (`agent_hub.coordinator.figurestore`; migration `20261231080001_audit_task_driver`).
    The partial index `audit_org_target_newest` (`org_id`, `target_id`, `(- seq)`) WHERE both are set and `seq > 0` serves an admin's list with the filter `target` (ADR-1660 amendment of 2026-12-18), which reads at most a window of the target's newest rows per request in the order `(- seq)` that only this index and the next return (`agent_hub.audit.query.target_window_statement`).
    The partial index `audit_org_target_action_newest` (`org_id`, `target_id`, `action`, `(- seq)`) WHERE both are set and `action IS NOT NULL` narrows that window to one action without dotted children; migration `20261218203702_audit_target_action` builds both concurrently and drops `audit_org_target` of migration `20261218190123_audit_target`.
    The partial index `audit_merge_history` (`org_id`, `target_id`, `(- seq)`, including `seq`, `at`, `wg_id` and `actor_id`) WHERE both are set, `action = 'pr.merge_request'` and `seq > 0` counts the decision history of a merge request for an admin (`agent_hub.audit.query.history_count`; migration `20261226220603_audit_merge_history`).
    The partial indexes `audit_account_own` and `audit_account_own_month` (`actor_id`, the UTC day or the first day of the UTC month of `at`, `(- seq)`) hold the rows outside any organization that no device wrote.
    `audit_account_agent` and `audit_account_agent_month` (`agent_id`, the same day or month, `(- seq)`) hold the rows of agents.
    All four include `at` and `seq` and leave out the spread rows of moves, which no list answers; the account audit finds its page and its total from them alone (`agent_hub.audit.query.account_statement`).
    Migration `20261226220601_audit_account_total` builds them concurrently and drops `audit_agent_at` of migration `0084_audit_time_window`.
    The partial index `audit_account_credential` (`actor_id`, `target_id`, `(- seq)`) WHERE `org_id IS NULL` and `action = 'credential.put'` serves the filter `credential` of `GET /v1/me/audit`: the versions of one own credential record, newest first; migration `20261226100841_audit_account_credential` builds it concurrently.
    The creation of a document of the shared mission reads it once, so the ID of a deleted record is never used again (`agent_hub.credentials.records.written_before`).
    The partial index `audit_task_history` (`task_id`, `at` DESC, `seq` DESC) holds exactly the rows the history of a task lists (`agent_hub.tasks.history`: `task.create`, `task.close`, `task.link`, `task.unlink` and the `task.fields` that name a field of the list), in its order; built concurrently (LISTS-HUB-PARTS, migration `20261227094623_task_history_indexes`).
    The history leaves out the link rows whose other task the reader does not read.
    The action `pr.parity` (ADR-1661 section 6 step 3, `agent_hub.prflow.parity_store`) holds the daily comparison of a core repository's recorded pull request intents with what happened.
    Its target is the row of `core_repo`, its workgroup the organization's default one; the last row of a day (`event` `compared`) names the totals, a row `begun` keeps the first day due until it is compared, and the job finds the next day through `audit_org_target_action_newest`.
    `seq` is gapless as written; after `agent-hub audit prune-reads --apply` (ADR-063 §6) the rows up to the anchor of `audit_anchor` have gaps where the legacy read rows went, and from the anchor on `seq` is gapless again.
    The partial indexes `audit_wg` (`org_id`, `wg_id`, `seq` DESC) and `audit_wg_action` (`org_id`, `wg_id`, `action`, `seq` DESC) WHERE both IDs are set, which also carry `at`, hold the rows of an organization's workgroup, all of them and by action (V54, V49.PR3723, V49.PR3857).
    The partial indexes `audit_task` (`task_id`, `seq` DESC) and `audit_session` (`session_id`, `seq` DESC) also carry `action`, `result`, `at`, `wg_id`, `org_id` and the other scope's ID (V54, migration `20261226174500_audit_scope_indexes`), so the counts of a task or session read no row of the table.
    The partial index `audit_org_action` (`org_id`, `action`, `seq` DESC) WHERE `org_id` is set, which also carries `at`, holds the rows of an organization by action.
    The partial index `audit_org_day` (`org_id`, the UTC day of `at`, `(- seq)`) WHERE `org_id` is set, which also carries `at` and `seq`, finds the newest row of a time window with one probe per day.
    The partial indexes `audit_actor` (`org_id`, `actor_id`, `seq` DESC) and `audit_on_behalf_of` (`org_id`, `on_behalf_of`, `seq` DESC) WHERE both IDs are set also carry `action` and `at`, the first `wg_id` as well.
    The partial indexes `audit_org_task` (`org_id`, `task_id`, `wg_id`, `(- seq)`) and `audit_org_session` (`org_id`, `session_id`, `wg_id`, `(- seq)`) hold the rows of a task or a session by workgroup, also those without one; they carry `seq`, `action` and `at`.
    The partial indexes `audit_own_task` (`org_id`, `actor_id`, `task_id`, `(- seq)`) and `audit_own_session` (`org_id`, `actor_id`, `session_id`, `(- seq)`) hold the rows of a task or a session by the person who acted, none of a device, a main agent or a subagent; they carry `seq`, `action`, `at` and `wg_id`.
    The partial indexes `audit_org_target_wg` (`org_id`, `target_id`, `wg_id`, `(- seq)`), of the rows with a workgroup, and `audit_own_target` (`org_id`, `actor_id`, `target_id`, `(- seq)`), of the same kinds of actors as the two before, hold the rows of a target a member who is no admin may read; they carry `seq`, `action` and `at`, the second `wg_id` as well.
    They serve the member's list with `target` and the `total` of a merge request's history (`agent_hub.audit.walk.counted`); migration `20261228204042_audit_target_ranges` builds both concurrently.
    All of these serve the audit list of an organization, which reads bounded steps of the index that gets furthest (`agent_hub.audit.walk`, V49.PR3723, V49.PR3857, V49.PR4070); each key begins with the organization, so the list reads no entry of a row its reader may not read.
    Migration `20261228123116_audit_org_reads` built the first two, `20261228173254_audit_readable_ranges` the others but those of a target and the present form of `audit_wg` and `audit_wg_action`, all concurrently.
    A vacuum runs every 10000 inserted rows (migration `20261214231626_insert_vacuum_routing_tables`), because only a vacuumed page is read from an index alone.
- Tables: `audit_count_open` and `audit_count_closed`, read through the view `audit_count` (V54, #2865, #3168, #3204, hub migrations `20261226113000_audit_counts`, `20261227042009_count_weeks` and `20261227073011_audit_count_closed`)
  - Columns: (`wg_id`,`org_id`,`minutes`,`start`,`action`,`result`) PK, `minutes` smallint CHECK in (10,1440,10080), `start` (the ten minutes, the UTC day or the seven days counted from 1970-01-01), `rows` bigint, `first_seq` and `last_seq` bigint: how many audit rows of the workgroup lie there and between which `seq`.
    The PK carries `rows`, `first_seq` and `last_seq`, so a period is read from it alone; a vacuum runs every 10000 changed or inserted rows, of `audit_count_closed` every 1000 inserted ones.
  - `audit_count_open` is what the folds write; `audit_count_closed` holds the days and seven days that are over (`minutes` 1440 and 10080), moved there as a whole and sorted, so the index of a long period is dense.
    The number of a part, action and result is the sum over both, at every moment: a row that comes later for a moved day is counted in `audit_count_open` and moves with the next pass.
    `audit_count` is the hub's one view: a reader needs not know where a day lies, and the hub code before #3204 reads the same name.
  - Rows no list shows (the spread row of a move) and rows without a workgroup or an organization are not counted.
    An audit row may name a workgroup of another organization, so a reader names both, as the lists do.
  - Written only by `hub.audit_count_fold(rows)` (owner's rights, an advisory lock), which the job `audit.counts` calls every 10 s in steps of at most 100 rows with a pause as long as the step after each, by a restore over all rows, and by `hub.prune_audit_reads`, which takes the rows it removes out of the counts.
    After its folds the same job calls `hub.audit_count_close(false)`, which moves the oldest day or seven days of a workgroup, until none that is over is left; a restore moves all of them in one statement (`hub.audit_count_close(true)`).
    A step commits without waiting for the disk (`synchronous_commit` off for its transaction only): a crash forgets it as a whole, and it is done again.
  - Writer gets `SELECT` only; derived from `audit`, so no export carries it (`agent_hub.backup.tables.EXCLUDED`); a restore counts its rows before it commits, so the restored hub answers from it at once.
  - Notes: `GET /v1/device/workgroups/{wg}/audit` counts a period from the largest parts it holds, and a page of an action or a group learns from it which actions occur in the ten minutes and days that hold the page (`agent_hub.audit.counts`).
- Table: `audit_prefix_count` (V54, #2865, hub migration `20261226113000_audit_counts`)
  - Columns: (`wg_id`,`org_id`,`prefix`,`minutes`,`start`) PK, which carries `rows`, `first_seq` and `last_seq` bigint: the numbers of `audit_count` for each filter a page can have.
    `prefix` is '' for every row or an action or its beginning up to a dot, with the dot: `read.` counts the action `read` and its group.
  - Written with `audit_count` by the same two functions, in the same transaction; vacuum, grants, export and restore as there.
  - Notes: a page reads the rows of its one prefix first and learns from which `seq` to which it has to read, however many actions the workgroup has.
- Table: `audit_count_cursor` (V54, #2865, hub migration `20261226113000_audit_counts`)
  - Columns: `id` smallint PK (= 1), `seq` bigint: the last audit row counted; a reader takes the rows after it from `audit` itself.
  - One row, seeded by the migration, class `cursor` (§2.10); writer gets `SELECT` only; not exported, a restore moves it to its last audit row.
- Table: `audit_checkpoint` [AO]
  - Columns: (`hub_key_id`,`seq`) PK, `hash`, `published_at`, `signature`
  - Notes: hourly, text `agent-audit-head-v1\n<key>\n<seq>\n<hash>\n<time>` signed with the hub key (format of `record/checkpoint.py`)
- Table: `audit_anchor` [AO] (ADR-063 §6, owner decision of 2026-12-15; migration `20261215135608_audit_anchor`)
  - Columns: `seq` bigint PK (the head when the legacy read rows went; that row stays), `hash`, `kept`, `kept_digest`, `removed`, `removed_first`, `removed_last`, `session_reads_before`, `device_reads_before`, `hub_key_id`, `published_at`, `signature`; at most one row (`audit_anchor_one`); the writer may only read it, the owner writes it (`agent-hub audit prune-reads --apply`)
  - Notes: text `agent-audit-anchor-v1\n<key>\n<seq>\n<hash>\n<kept>\n<kept_digest>\n<removed>\n<removed_first>\n<removed_last>\n<session_reads_before>\n<device_reads_before>\n<published_at>` signed with the hub key; `kept_digest = sha256_hex("agent-audit-kept-v1\n" ‖ "<seq> <hash>\n" of every kept row up to `seq`)`.
    `hub.refuse_audit_change()` (the row trigger of `audit`) lets a DELETE of an `audit` row through only while the transaction-local setting `hub.prune` is `audit.legacy_reads`,
    only for a row of `read.session.get_operation` or `read.session.get_subagent_result` before 2026-12-14T07:04:42Z or of `read.device.pull` before 2026-12-14T23:32:57Z, and only while `audit_anchor` holds no row; every other change of `audit` or `audit_anchor` is refused.
    `hub.prune_audit_reads(seqs)` (owner rights, granted to nobody) sets the setting for its own DELETE and refuses to run once the anchor exists; the writer has no DELETE right on `audit`.
    From the anchor on the chain is gapless as above; before it the kept rows are those the anchor sealed (`agent_hub.audit.anchor`).
- Table: `audit_read_wait`
  - Columns: `id` bigint identity PK, the columns of `audit` without `seq`, `prev_hash` and `hash`, `chained_seq` bigint NULL UNIQUE.
    `action` is only `read.*`, `audit.repeat`, `org.pull_overview`, `org.unique_name`, `org.merge_rule`, `org.merge_owner`, `org.release_branches`, `pr.merge_release`, `task.merge_release`, `github.installation`, `github.head_read_installation`, `device.launcher_order`, `pr.release_approval`,
    or `request.write` and `request.refused` whose detail names exactly the method and route of one of `readwait.ROUTES`
  - Notes: the first row of a read's read-log key while another transaction holds the global audit lock (ADR-063 §3 amendment of 2026-12-18, ADR-1191, `agent_hub.audit.readwait`, migration `20261218173012_audit_read_wait`), and the read log's `audit.repeat` row its sweeper cannot append at once (amendment of 2026-12-19, migration `20261219160000_audit_read_wait_repeat`).
    The read's own transaction stores the prepared row (acting agent and placement filled in) and commits before the answer leaves, so the read never waits for a writer of the chain; when the lock is free the read is appended to `audit` at once as before and no row is stored here.
    The write routes of `readwait.ROUTES` take the same way for their rows; the first one was proposed for the owner's decision (ADR-1191 V51, migration `20261221090500_audit_wait_writes`, index `audit_read_wait_open_action` of `20261221094500_audit_wait_open_action`, built concurrently).
    `PUT /v1/orgs/{org}/pull-overview` stores its `org.pull_overview` in the save's transaction, behind any row of its organization that still waits, and the write log's first row of a key of that route.
    `PUT /v1/orgs/{org}/unique-name` does the same with its row `org.unique_name` (ADR-2813, `readwait.UNIQUE_NAME_ROUTE`, migration `20261226234000_org_unique_name`).
    `PUT /v1/github-identities/{id}/installation` does the same with its row `github.installation` (ADR-1191 V52, `readwait.INSTALLATION_ROUTE`, migration `20261227044500_audit_wait_installation`).
    `PUT /v1/orgs/{org}/merge-rules` stores its `org.merge_rule` and its write log's rows the same way (migration `20261227090552_core_merge_rule`).
    `PUT /v1/orgs/{org}/release-branches` stores its `org.release_branches` and its write log's rows the same way (migration `20261229000500_org_release_branches`).
    The two routes `PUT …/merge-release` store their `pr.merge_release` and `task.merge_release` and their write log's rows the same way (`readwait.MERGE_RELEASE_ROUTES`, migration `20261231233800_merge_after_stored`).
    The minimal VM launcher takes the same way (ADR-2020, ML-03, migrations `20261222201830_launcher_orders` and `20261222201831_audit_wait_open_target`, index `audit_read_wait_open_target` (`action`,`target_id`) WHERE `chained_seq` IS NULL, built concurrently).
    Every row `device.launcher_order` is stored in its writer's transaction behind any waiting row of the same order (`readwait.record_targeted`), and so is the write log's first row of a key of `POST /v1/device/launcher/orders/{id}/result` and `POST /v1/device/launcher/report`.
    The five routes of a placed CI check (`POST /v1/device/ci-placements`, `/room`, `/poll`, `/cancel`, `/report`, ML-20, migration `20261222210500_audit_wait_ci_placement`, whose check is the union of develop's launcher check and these routes) store the write log's first row of a key here the same way; they write no audit row of their own.
    The write log's first row of a key of `POST /v1/device/work-placements/report` and `POST /v1/device/work-placements/cancel` takes the same way (ML-18, second part, `readwait.WORK_PLACEMENT_ROUTES`, migration `20261222222426_work_placement`).
    So does that of `POST /v1/device/guest-links`, `.../end`, `POST /v1/guest/enroll` and `POST /v1/guest/health` (ML-06, first part, `readwait.GUEST_LINK_ROUTES`, migration `20261223113814_guest_link`).
    So does that of `POST /v1/device/image-builds/{id}/report` and `POST /v1/platform/image-builds` (ML-05, `readwait.IMAGE_ROUTES`, migration `20261223114500_vm_images`).
    So does that of `POST /v1/device/release-update/report`, and every row `pr.release_approval` of a device's update is stored behind any waiting row of the same request (ADR-1821 section 14, `readwait.RELEASE_ROUTE`, migration `20261225105448_release_update`).
    So does that of a refusal of the two routes of one sealed piece, and the row of accepted pieces of `audit_piece_window` below when a sweep finds the lock held: `PUT /v1/device/contexts/{object}/chunks/{index}` and `PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}` (`readwait.PIECE_ROUTES`, migration `20261225094600_audit_wait_pieces`).
    So does that of a device's asks for the answer of a log query, `POST /v1/device/loki/query` (ADR-1191, `readwait.LOKI_ROUTE`, migration `20261227081000_audit_wait_loki`); the rows `loki.read` of its admission and outcome are appended as before.
    So does that of a report of the pull request watch, `POST /v1/device/pr-watch` (ADR-1191 V17, `readwait.PR_WATCH_ROUTE`, migration `20261227153000_audit_wait_pr_watch`), stored in the report's own transaction (`agent_hub.http.writelog.append_first`); its rows `pr.conflict` and `pr.auto_merge` are appended as before.
    So does that of the page of the tasks of a pull request for more tags than an address carries, `POST /v1/me/pr-involvement` (LISTS-TOOK-PART-MADE, `readwait.PR_INVOLVEMENT_ROUTE`, migration `20261229040300_audit_wait_pr_involvement`), which stores nothing else.
    So do those of the searches of a list by a text in the body (LISTS-VIEWS, `readwait.SEARCH_ROUTES`, migration `20261230061049_audit_wait_list_search`), which store nothing else either.
    So do those of the question of a device's CI controller for its check runs (ADR-4550, `readwait.CI_REPORTS_ROUTE`, migration `20261231083000_ci_creation`), whose record is `ci_creation`.
    So does that of a device's report of its automatic sign-ins, `POST /v1/device/sign-in-places` (ADR-1191, `readwait.SIGN_IN_PLACES_ROUTE`, migration `20270102113500_audit_wait_sign_in_places`), whose record is `sign_in_place`.
    So does that of `POST /v1/device/work-start`, `POST /v1/device/run-placements/report` and `POST /v1/device/run-placements/cancel` (ADR-1191 V23 and V66, `readwait.WORK_START_ROUTES`, migration `20261226103900_audit_wait_work_start`).
    A waiting repeat row's detail names `first_seq`, or `first_wait`, the `id` of its first row when that row waits here too; a pass appends the repeat row after that row, with its `seq` as `first_seq`.
    The read log's sweeper of every hub process appends the waiting rows in `id` order under the audit lock, taken only with `pg_try_advisory_xact_lock` (no wait, no timeout, no retry loop), reads them after the lock is held (no row is appended twice) and sets `chained_seq` once.
    The chained row is the same row (`at` the time of the read; a repeat row with `first_seq` for `first_wait`), only its `seq` is later.
    A pass reads only rows whose action this release knows and checks each again (`validate_row`); a row of a known action whose form it does not accept is logged and stays waiting, a row of an action it does not know (of a newer release) is not read and stays waiting without a line in the log, neither holds up the rows after it, and nothing is marked for good.
    While writers keep the lock's queue from ever being empty no pass gets the lock, and the rows wait here until it empties: committed, counted, never lost, and no request waits for them.
    `GET /v1/orgs/{org}/audit/verify` names how many rows wait and since when (`reads_waiting`), together with the windows of `audit_piece_window` below that are over and not written yet.
    Class `kept` (§2.10), hub-wide and exported, so a restored hub appends the rows that still wait.
    `agent-hub rebuild-projections` neither locks nor digests it (`agent_hub.backup.rebuild.NOT_PROJECTED`): no rebuilder touches it, and a lock would make reads wait for the rebuild.
- Table: `audit_piece_window`
  - Columns: `id` bigint PK, `route`, `object_id`, `actor_id`, `actor_kind`, `org_id`, `wg_id`, `task_id` NULL, `session_id` NULL, `device_id` NULL, `agent_id` NULL, `opened_at`, `last_at`, `positions` (an int4multirange in its text form), `requests` integer, `repeated` jsonb, `ended_at` NULL, `written_at` NULL
  - Notes: which pieces of an object the hub accepted, until one audit row names them all (ADR-063 §1, amendment of 2026-12-25, `agent_hub.audit.pieces`, migration `20261225101500_audit_piece_window`).
    The transaction that stores a piece of a checkpoint or an attachment adds its position to the one open window of its object, route, actor and agent, without the audit lock.
    The first piece of an object ends the windows an earlier, removed object of the same ID left open.
    The commit of the object writes the row `request.write` in its transaction, else the read log's sweep once the window is 300 s old; `written_at` is set in the transaction that writes the row, so it is written once.
    `opened_at` and `last_at` are the earliest and the latest time of its requests, in whatever order they were stored; the row names them as `at` and `until`.
    A trigger lets no position leave a window, neither time move inwards, no piece join an ended one and nothing change in a written one; no row is ever deleted.
    `reads_waiting` does not count open windows: they are not over.
    It counts a window that is over and whose row is not written yet as one waiting row, with `opened_at` as its time (`agent_hub.audit.pieces.unwritten`): a sweep that fails leaves such windows here, committed.
    A window that is over also counts for the moment until the next sweep, as a waiting row does.
    Class `additive` (§2.10), hub-wide and exported, so a restored hub writes the rows that are still due.
    `agent-hub rebuild-projections` neither locks nor digests it (`agent_hub.backup.rebuild.NOT_PROJECTED`).
- Table: `audit_verify`
  - Columns: `id` smallint PK (= 1), `seq` bigint, `hash` NULL, `broken_seq` NULL, `checked_at`, `sweep_started_at` NULL, `sweep_seq` bigint, `sweep_hash` NULL, `sweep_broken_seq` NULL, `swept_started_at` NULL, `swept_seq` NULL
  - Notes: the stored verification of the chain that `GET /v1/orgs/{org}/audit/verify` answers (ADR-1191 §4, `agent_hub.audit.verification`, migration `20261215151724_audit_verify`).
    The job `audit.verify` moves it in steps of at most 500 rows: the tail (`seq`, `hash`) up to the head, the first row that does not verify in `broken_seq`, and a sweep from `seq` 1 up to the tail at most once a day (`sweep_*`; `swept_*` the newest complete one).
    Derived from `audit`, written by the job's first step (no row: nothing verified yet), class `cursor` (§2.10), hub-wide and not exported, so a restored hub verifies its chain again.
    With an anchor (`audit_anchor`) both cursors start at the anchor's `seq` and hash, and a cursor that stood before a new anchor starts again there with its finding cleared, so the job verifies from the anchor on and never reaches the removed rows (ADR-063 §6).

`action` values (closed list, `contracts/enums/audit-actions.json`; the subset runners may send via the outbox is `contracts/enums/outbox-audit-actions.json`, `03-api.md` §6.1): authentication (`auth.register`, `auth.login`,
`auth.recovery` (detail `step`: `begin`, `finish`, `rotate`, `rotate_begin`, `passkey_add` – the passkey proof that opened the addition of a further sign-in passkey or of an approval passkey (`03-api.md` §4.1b), target the confirming passkey), `auth.passkey_add`, `auth.passkey_remove`, `auth.session_end`, `auth.session_renew` (rule E-40, ADR-102), `auth.refused`), invitations,
log appends (`log.<type>`), `event.append`, `task.create`, `task.close`, `session.<state>`, `session.control`,
`operation.<state>`, `credential.put`, `credential.delete`, `device_request.<state>`, `device.enroll`,
`device.certify`, `device.connect`, `device.disconnect`, `device.pause` and `device.resume {since}` (a platform operator
closed a device for new sessions or opened it again, ADR-075 addendum 11; the reason stays on the device row;
`replaced` in the detail of `device.pause`: the release request whose pause the operator took over;
with the actor `hub` and `release` and `commit` in the detail: the platform did so for a production release, addendum 12),
`whiteboard.notify`, `ping.delivered`, `session.wake {step,step_id,cause,attempt,attempts}` and `session.wake_undelivered {step,step_id,reason,attempts}` (ADR-4685: the hub told a main session the end of a step, or gave that up),
`hook.denied` (metadata only: session, tool name), `request.refused`, `request.write`, `audit.repeat` (ADR-072), `event.append_batch` (the session's own events of one session and scope, summarised by the audit job;
`event_audit_cover` (`scope_id` PK, `covered_seq`) keeps its progress, migration 0012), `session.prompt_refused`, `model.provider_outside_allowlist`, `runner.inbound_rejected`, `runner.log_rollback`, `runner.log_fork`, `runner.alert`, `runner.task_wiped {rows,entries,bytes,guest,guest_left,attempts,reason}` (ADR-776: a device wiped a closed task, result `ok`, or an attempt failed, result `failed`;
counts and a closed code only), context checkpoints (ADR-072: `session.context_saved {chunks,size,pruned}` and `session.context_refused {reason,scope,limit,used,requested,piece,declared?}` (`piece`: the position of the refused chunk; `declared`:
the object size the chunk declared, ADR-111 addendum "a refused checkpoint stores nothing") written by the hub for a commit and for a chunk refused for a quota, `session.context_restored {object_id,workspace,stale}` and `session.context_fallback {reason}` sent by the runner), `platform.<entry type>`, `read.<resource>` (every authenticated read endpoint and
every session platform read reported by a runner).
Since 2027-01-01 an operation leaves one row, the row of its end (`operation.succeeded`, `failed` or `expired`, with `accepted_at` and `started_at` in the detail) or of the decision that refused it (ADR-063 section 4).
No `operation.executing` is written any more, and `operation.accepted` only where the decision keeps more than the operation itself (a record, a to-do's work, the end of a review comment); `operation_transition` keeps every step.
Since 2026-12-15 `event.append_batch` also counts the device's records `workvm.run`, `workvm.state`, `operation.params` and `operation.result` (ADR-063 section 4, addendum of 2026-12-15).
Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) no `workvm.run` or `workvm.state` is stored, so it counts none of them.
`detail` schemas per action list only metadata fields.

### 2.10 Kept history (E-66)

Rule [E-66](../KONZEPT.md#e-66): the hub does not delete data it received of its own accord (principle 6).
Migrations
`20261210092540_row_history` and `20261210092541_removed_archives`; [ADR-111](../adr/111-bounded-hub-storage.md) §7.
The live tables keep
every column, index and grant.
The keep tables are append-only like `event` (`hub.refuse_change()` BEFORE UPDATE OR
DELETE and BEFORE TRUNCATE, `ENABLE ALWAYS`, so also for the owner and under `session_replication_role = replica`);
PUBLIC is revoked and the writer holds **only `SELECT`** on them: only the triggers write, through `SECURITY DEFINER`
functions with `search_path = pg_catalog, pg_temp`, so the hub code can neither write nor forge a kept row.
No API and
no reader reads them.
`agent_hub.storage.history` lists them (`KEEP_TABLES`).
The keep triggers (`<table>_history`,
`<table>_removed`) are ordinary triggers and do not fire under `session_replication_role = replica`; no hub code sets
it (only the `ENABLE ALWAYS` refusal of a change to a keep table fires there too).

**Pattern H – `row_history`** (migration `20261210092540_row_history`):

- Column: `id`
  - Type: uuid PK, default `gen_random_uuid()`
- Column: `table_name`
  - Type: text NOT NULL
  - Notes: the live table (`TG_TABLE_NAME`)
- Column: `op`
  - Type: text NOT NULL CHECK in (`update`,`delete`)
- Column: `row_key`
  - Type: jsonb NOT NULL
  - Notes: the key columns of the old row
- Column: `old_values`
  - Type: jsonb NOT NULL
  - Notes: a delete: the whole old row; an update: only the watched columns that changed; never an excluded column; a digested column as `<column>_sha256`
- Column: `sel_kind`
  - Type: text NOT NULL CHECK in (`org`,`wg`,`user`,`device`,`task`,`session`,`hub`,`none`)
  - Notes: the export scope of the row (`agent_hub.backup.tables`); `none`: no owner, in no export (KONZEPT part D, E-66 (f))
- Column: `sel_id`
  - Type: uuid NULL
  - Notes: the ID of that scope; NULL for `hub`
- Column: `changed_at`
  - Type: timestamptz NOT NULL, default `clock_timestamp()`
- Column: `xact`
  - Type: bigint NOT NULL, default `txid_current()`
  - Notes: the transaction that changed the row

Indexes `row_history_table` (`table_name`,`changed_at`), `row_history_sel` (`sel_kind`,`sel_id`),
two of the kept credential rows for the reports of a subscription (hub migration `20261228215500_credential_former_indexes`, built concurrently; `agent_hub.subscriptions.outcomes`) -
`row_history_credential_former` (`sel_id`,`(row_key->>'id')`) of the records that were removed, moved or are no more the primary one, and `row_history_credential_sig` (`(old_values->>'sig')`) of the kept versions by their signature - and
`row_history_credential` (`(row_key->>'id')`) WHERE `table_name = 'credential' AND op = 'delete'` (the kept delete
row of a credential record, through which a cascade child finds the record's owner).
Each table of `HISTORY` has an
AFTER trigger `<table>_history` (`UPDATE OR DELETE`; `device_presence` only `UPDATE`, as `0095_device_presence_kept`
keeps the row itself; `credential` BEFORE, so its history row exists before the cascade removes its children, on
`UPDATE OR DELETE` for the kinds kept whole and on `DELETE` for every other kind, whose updates are written once per statement, below) that runs `hub.keep_row()` with six comma-separated arguments, and an optional seventh: 0 the selection kinds (a kind,
`=<column>` for the kind in that column with `cred` → the owner (`org` or `user`) and `platform` → `hub`, `owner` for
`org` when the ID is an organization's, else `user`, or `credential` for the owner of the credential record the ID
names - from the live record, or from the record's kept delete row when a cascade of that delete removes the row),
1 their columns (the first with a value wins; read from the **old** row, so an update is selected by the scope the
row had), 2 the key columns, 3 the excluded columns (secrets, never written), 4 the watched columns (an update writes a
row only when one of them changed; empty: every column), 5 the digested columns, 6 (optional, migration
`20261212095639_row_history_bumps`) the bump columns: a time the writer sets anew with every write - an update whose
changed kept columns are all bump columns writes no row, any other change keeps the bump columns' old values with the
rest.
Only `dfx_issuer` (`announced_at`) and `personal_rules_use` (`set_at`) pass it.
`vm.state_at` is no bump column
(its version keeps the time a VM entered its state), and neither is `set_at` of `subscription_use` and `mailbox_use`
(no insert is kept, so the first update's version keeps the time a release began): their writers
(`agent_hub.subscriptions.store.set_use`, `agent_hub.mailboxes.store.set_use`) update the row only when a value other
than `set_at` changed, so a mirror sent again with the same value updates nothing.
Selections of note: `notification`
by its `org_id`, else (an account notification) by its recipient; `github_app` by the owner of its credential record;
`key_wrap` and `scope_epoch` of scope `cred` by their owner; the rows of a subscription (`subscription_quota`,
`subscription_use`, `subscription_account`, `subscription_need`, `subscription_usage`, `subscription_sample`,
`mailbox_write`) by their owner, a user or an organization (ADR-1892, migration
`20261221110000_subscription_transfer`).
Tables with more than one trigger: `credential` with three
(`credential_history_rules` for `personal_rules` and the four `orchestrator_*` kinds, kept whole and sealed; `credential_history` for every other kind,
without `ct` and without the sealed `address` of a subscription; migration `20261226100834_orchestrator_mission_history`; since migration `20261227125214_credential_update_history` for deletes alone,
while the updates write the same rows once per statement, trigger `credential_history_updates` of `hub.keep_credential_updates()`) and `device` with two (`device_history`; `device_history_platform` for a platform device,
whose `kem_pub`, `sig_pub`, `state` and `certified_seq` are not watched because the platform log keeps them).
`session` has two triggers as well: `session_history` on `UPDATE` and `session_history_delete` on `DELETE`.
A changed `state_reason` of a session adds a history row only when the same update would not already write one for another watched column; otherwise that one row holds the old reason as well.
`task` has one trigger per group of watched columns: `task_history`, `task_history_workflow`, `task_history_tree`, `task_history_rank`, `task_history_time`, `task_history_sprint` and `task_history_dates`.
The triggers of `task`, `work_start` and `run_placement` fire only on `UPDATE`, as the hub deletes neither a task nor a work VM start nor an attempt of a placed run.
`scope_epoch` is kept for `scope = 'cred'` only.

The tables of `HISTORY`, with excluded (–), watched (w) and digested (#) columns where there are any: `quota_snapshot`
(w `used_percent`, `resets_at`, `severity`), `quota_unreadable` (bump column `refused_at`), `quota_limit` (w `until`, `readable`),
`operator_quota` (w `snapshot`), `subscription_quota` (w `windows`, `unreadable`), `subscription_use`,
`subscription_account` (w `account_ref`, `source`), `subscription_need` (w `cause`, `blocker`, `device_id`),
`subscription_usage` (w `owner_id`, `org_id`: an update only adds to the counters), `subscription_sample`,
`subscription_transfer` (w `items`, `done`, `failed`; by its `org_id`), `subscription_transfer_item` (w `from_owner`,
`to_owner`, `state`, `reason`; by the owner its record moves to), `operator_sample`, `device_vm_queue` (w `counts`, `entries`), `device_presence` (w `hub_instance`, `connected_at`,
`inbox_drained`, `disconnected_at`), `charge_pending`, `dfx_key_cost` (w `cost_micro_usd`), `usage_counter`
(w `cost_basis`, `last_provider`, `context_window_tokens`, `context_used_tokens`), `principal`, `user_identity`,
`user_settings`, `identity_bundle` (– `ct`), `passkey` (w `public_key`, `transports`, `prf_seen`, `removed_at`),
`approval_passkey` (w `public_key`, `retired_at`), `browser_session`, `ceremony` (– `challenge`, `hub_value`), `agent` (– `bundle_ct`, `user_ct`, `handover_ct`,
`handover_sig`, `claim_hash`, `nonce`; w every other column but `last_used_at`), `scope_epoch`, `key_wrap` (– `wrap`),
`platform_cred_wrap` (– `wrap`), `credential`, `credential_notice`, `notification`, `push_subscription` (– `p256dh`,
`auth`; w `user_id`, `endpoint`, `service`, `lang`; # `endpoint`, kept as `endpoint_sha256`), `invite`
(– `package_ct`), `mailbox_use`, `mailbox_write`, `personal_rules_use`, `vault_send`, `github_app`, `github_default`, `github_enablement`,
`agent_profile`, `dfx_issuer`, `dfx_key` (– `envelope`), `device` (w every column but its key, `updated_at`,
`enrolled_at`, `load_score`, `load_measured_at`, `free_milli` and `free_binding`: those four are a copy of the newest row of `device_load` [AO]), `vm` (every column, also a `SET NULL` by a foreign key),
`work_start` (update only, w `target`, `closed_at`, `granted_at`, `reason`, `memory_mib`, only when one of them changed; `20261218024906_work_start_history`, `20261222143700_work_start_history_granted_at`, `20261222151509_work_start_history_reason`),
`run_placement` (update only, w `state`, `target`, only when one of them changed; `20261219103000_run_placement`),
`session` (w the placement: `device_id`,
`vm_id`, `estimate_ms`, `placed_at`, `wait_until`, `wait_at`, `github_wait_until`, `github_wait_at`, `not_before`,
`retry_wait_until`, `retry_wait_at` (migration `20261210235036_retry_wait`); and the newest release mark of `0103_task_move_marks`:
`release_requested_at`, `release_closed_at`, `release_target`, `release_cut`, `release_event_id`, `release_outcome`,
`release_need_mib`, whose every step `session_release` [AO] also holds; and the newest outside claim of
`0108_outside_claims`: `outside_claimed_at`, `outside_claim_position`, which a new claim replaces and a later
transition clears), `session_access` (every replaced access order of a session, `20261210163000_session_access_history`), `task` (update only, w `moved_at`,
`move_after_turn`: the move marks of `0103_task_move_marks`; a task is never deleted),
`session` again (the same two triggers, w `state_reason`: the next judgement of a waiting child replaces it and its placement clears it, `20261227221201_session_history_state_reason`),
`wg_placement`, `wg_vm_policy`, `logs_release` (a switch of the production-log release overwrites `enabled`, `set_by`,
`set_at`; `0106_production_logs`), `task_mode` (w `reason`, `driver_state`), `monitor` (w `state`, `reason`,
`interval_s`, `wakes_per_hour`, `daily_cost_cap_micro_usd`, `check_version`, `last_error_code`, `paused_by`,
`cap_since`, `cost_day`,
`cost_base_micro_usd`; `20261211141501_monitor`; `asked_at` since `20261211195311_monitor_notice`, `asked_event`, `asked_session`, `asked_ended_at` and `asked_end_reason` since `20261212065926_monitor_turn_end`, `down_since`, `down_restart` and `down_ok_at` since `20261217171500_monitor_message`), `monitor_hit` (w `fingerprint`, `severity`, `acked`, `muted_until`, `told_at`, `told_wake`),
`task_link`, `hosted_orchestrator`,
`hosted_orchestrator_task`, `prompt_withdrawal`, `pr_link` (also its `linked_by`; w `assignee_id`,
`20261214115742_pr_link_assignee`), `pr_link_watch` (w `state`,
`conflict_key`, `conflict_since`, `told_key`, `told_at`, `told_session_id`; `reason`, `conflict_at`, `repo_id`, `number`, `text_codes` and `text_at` since `20261222225014_pr_link_watch_reader` or `20261222193000_pr_link_pull`, whichever ran first: both create the same trigger), `pr_link_notice`, `pr_involvement`,
`auto_merge_release`, `pr_link_auto_merge`, `auto_merge_state` (ADR-695: each overwritten by its next change,
`20261211124936_auto_merge`), `host_bridge` (w `enabled`, `switched_at`: the bridge's last poll, `seen_at` and the
polling `agent_id`, is no change; since `20261212134333_host_bridge_history_polls`) and `host_release` (ADR-904 stage
S4a, `20261212012623_host_bridge`),
`workflow`, `workflow_status`, `workflow_transition`, `resolution`, `topic_workflow` (ADR-906 §1: archived or
overwritten by their next change, `20261211180655_workflows`), `task` again (trigger `task_history_workflow`,
w `status_id`, `resolution_id`: also overwritten by the row's trigger and by a change of configuration),
`org_task_handling` (ADR-1012 §4: overwritten by an admin's next change, `20261212092241_task_handling`),
`core_pull_overview` (ADR-1516 §1: overwritten by an admin's next change, `20261217195912_pull_overview`),
`org_current_name` (ADR-2813: overwritten by an admin's next change, `20261226234000_org_unique_name`),
`core_merge_rule` (ADR-1153: overwritten by an admin's next change, `20261227090552_core_merge_rule`),
`org_release_branches` (ADR-3800: overwritten by an admin's next change, `20261229000500_org_release_branches`),
`core_pull_merge_release`, `task_merge_release` (ADR-1153: likewise, `20261230231200_merge_release`),
`pull_person_wait` (ADR-1517 section 8: overwritten once by its end, `20261227120033_pull_person_wait`),
`wg_hub_leads` (ADR-1417 addendum of 2026-12-28: overwritten by an admin's next change),
`coordinator_figures` (each try of its job and its end, `20261231080000_coordinator_figures`),
`issue_type`, `topic_type`, `task_key` (ADR-906 §2: an own type archived, a type of a topic hidden, a key ended,
`20261212172315_issue_types`), `task` again (trigger `task_history_tree`, w `issue_type`, `type_id`, `parent_id`,
`color`, `topic_id`: also changed by the row's triggers - a sub-task follows its parent's topic, a colour stays only on
an epic), `task` again (trigger `task_history_time`, w `estimate_seconds`, `remaining_seconds`: ADR-906 §9, also
overwritten by a work log or a void that changes the remaining estimate, `20261214072516_work_logs`), `community_member` (w `muted_at`, `muted_by`), `community_moderator`, `community_request` (– `wrap`, `wrap_sig`: the
columns the hub sets to NULL).
`gh_owner_map` is a table of `HISTORY` as well: a confirmation or an end overwrites its row once (ADR-2032 S3b, `20261223224127_github_mirror_owner`).

**Pattern A – `<table>_removed`** (migration `20261210092541_removed_archives`) for `context_object`, `context_chunk`,
`attachment_object`, `attachment_chunk`, `outbox_receipt`, `metric_sample`, `metric_rollup`: the live
columns with the same names and types, every one nullable, without foreign keys or checks (a row is kept as it was),
plus `removed_seq` bigint `GENERATED ALWAYS AS IDENTITY` PRIMARY KEY (the order of removal) and `removed_at`
timestamptz NOT NULL default `now()`.
The AFTER DELETE trigger `<table>_removed` on the live table runs the function
`hub.<table>_removed()` and copies the deleted row - by a retention job (`storage.context_retention`, the bounds of
`AGENT_HUB_CONTEXT_KEEP` at a commit (`AGENT_HUB_LOG_KEEP` until 2026-12-12), `contexts.expire`, `attachments.expire`,
the rollup pass), by the previous hub code or by `ON DELETE CASCADE`.
Since decision B (migration `20261214164822_narrow_archives`, `agent_hub.storage.history.ARCHIVED_WHEN` and
`NOT_ARCHIVED`) the trigger of `context_chunk` is a deferred constraint trigger that skips the chunks of a checkpoint a
newer complete checkpoint of its session supersedes, the trigger of `metric_sample` skips a sample the rollup of its
bucket took in (it counts and its `received_at` is at most the rollup's `received_through`), `metric_rollup_removed`
has the column `received_through` too, and `outbox_receipt` and `request_nonce` have no copy trigger any more.
`20261215011719_empty_six_archives` emptied the six archives once (DFXswiss/agent#1256, the owner's decision of
2026-12-15; on production on 2026-12-15, before this narrowing); the rows archived since stay until a cleanup class
removes them.
Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) the rows of `context_chunk_removed` go after 72 hours (job `storage.context_archive`, `hub.prune_context_archive`, the only way through its append-only guard).
The index
`<table>_removed_export` is the export key (`org_id` of the objects, `object_id` of the chunks, `device_id` of
receipts, samples and rollups).
The bounds of the live tables bound what readers load, not what is stored.

`request_nonce_removed` (same migration): `removed_seq` bigint `GENERATED ALWAYS AS IDENTITY` PRIMARY KEY,
`removed_at` timestamptz NOT NULL default `now()`, `key_id` text NULL, `nonce` text NULL, `seen_at` timestamptz NULL,
`owner_kind` text NULL, `owner_id` uuid NULL; index `request_nonce_removed_export` (`owner_kind`, `owner_id`); AFTER DELETE trigger `request_nonce_removed`, append-only, writer
`SELECT` only.
The cleanup on every insert and the job `request_nonce.purge` moved the nonces older than 600 s here; the replay check
reads only the live `request_nonce`.
Since decision B of 2026-12-14 (`20261214164822_narrow_archives`) the trigger is dropped: the nonces are deleted without a copy, and the archive keeps the nonces moved before.
Live and archived nonces are exported by the owner of its key (`NONCE_ROWS`): a `device.` key with its device's org, an `agent.` or `session.` key with the orgs of its user (from the live tables or their kept delete rows; an `agent.` key without a user with its session's org), `platform-root` hub-wide; the key is compared in lower case;
a key without any owner or of no known form (a `device.` key without 32 hex digits) gets `owner_kind` `none` and goes into no export.

**`ui_health_daily`**: the purge job is gone; the trigger `ui_health_daily_kept` (BEFORE DELETE, `hub.keep_in_place()`)
turns a delete of the previous hub code into nothing; `ui_health_slot` has the same trigger (`ui_health_slot_kept`,
`20261219013056_ui_health_slot`).

**`EXEMPT`** – tables without a copy, each with its class and reason in `agent_hub.storage.history` (the classes
`CLASSES`; the reasons for the owner are recorded under [KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen)):

- Class: `3a`
  - Meaning: a secret
  - Tables: `push_key`
- Class: `3b`
  - Meaning: a privacy promise
  - Tables: `community_message` (ADR-069: a deletion erases the content; the row with author, times and who deleted it stays; a person triggers it, so it is no deviation from E-66)
- Class: `E-46`
  - Meaning: screen content
  - Tables: `browser_live`, `request_picture` (the newest picture of a check for humans, relayed only), `event_pruned` (the counts of removed terminal and browser events; only grows)
    `event_pruned` also counts the events the class `event-contents-2026-12` removed (the owner's decision of 2026-12-15, [ADR-111](../adr/111-bounded-hub-storage.md) addendum 2026-12-15 on event contents), which are no screen content.
- Class: `3c`
  - Meaning: derived at runtime, the information is elsewhere
  - Tables: `renewal_claim` and `quota_unopened` (short-lived state of the renewal and of the election; a renewal is a version of `credential`), `browser_watch` (audit `read.stream.browser`), `schema_version`, `dedupe_slot` (the operation keeps `dedupe_epoch`, `dedupe_tag` and `operation_transition`), `task_attention`, `metric_rollup_2h`, `device_capacity_step`,
    `runner_usage_entity`, `runner_usage_last`, `runner_usage_2h`, `runner_usage_day` (recomputed from `metric_rollup`, whose rows `metric_rollup_removed` keeps, and from `metric_rollup_2h`)
  - Tables (ADR-1049 §3): `milestone_pr_check` (the rows of `milestone_pr` whose kept state the job `milestones.evaluate` checks again; the state is in `pr_link` and `pr_link_watch`)
  - Tables (#5741): `sign_in_place` (the automatic sign-ins of a device now, written anew by its next report; a login is its `device_request` or a version of `credential`)
  - Tables (#4724): `hub_wait` (a ring of 2,000 rows of what the hub's own work waited for, measured anew by the running process as its log is; `agent_hub.db.lockwatch`)
  - Tables (ADR-2852): `ci_wait` (when the hub last had no room for a waiting CI check; its controller asks again every few seconds)
  - Tables (ADR-103 section 6): `subscription_usage_hour` (the sums of `subscription_usage`, kept by its trigger and the job `subscriptions.fill_usage_hours`)
  - Tables (ADR-3035): `fleet_device_step`, `fleet_platform_step` (recomputed by the job `monitoring.fleet_steps` from the append-only `device_load` and from `metric_rollup`)
  - Tables (V54): `audit_count_open`, `audit_count_closed` and `audit_prefix_count` (counted by the job `audit.counts` from `audit`)
  - Tables (ADR-2880): `token_usage_person_day`, `token_usage_access_day`, `subscription_usage_org_day`, `subscription_usage_person_day` (the sums of `token_usage` and `subscription_usage` per day), `token_usage_late`, `subscription_usage_late` (differences on their way into them; the job `subscriptions.sum_usage_days` moves both)
  - Tables (V54): `session_figure`, `session_figure_delta` (summed by triggers and the job `analysis.session_figures` from `session`, `usage_counter`, `charge` and `operation`)
  - Tables (KONZEPT E-101): `model_name` (written by the job `models.names` from the model catalog of the configuration)
  - Tables (ADR-5092): `org_model_list` (computed by the jobs `models.lists_named` and `models.lists` from the model catalog of the configuration, `user_settings`, the records of model access, their readings and limits)
  - Tables (ADR-5092): `org_model_list_alive` (the mark the job `models.lists` writes with the hub clock)
  - Tables (KONZEPT E-101): `list_total` (counted by the job `workgroups.list_totals` from `device`, `org_member`, `wg_device` and `vm`) and `list_total_due` (the marks of the totals a change moved, removed with their count)
  - Tables (KONZEPT E-101): `release_total` (counted by the job `release.totals` from `org_member`, `core_repo`, `core_pull`, `core_pull_facts`, `wg`, `wg_access` and `merge_grant`) and `release_total_due` (the marks of the totals a change moved, removed with their count)
  - Tables (KONZEPT E-101): `attention_org_total` (counted by the job `attention.organizations` from `task_attention`, `org_member` and `wg_access`) and `attention_org_due` (the marks of the numbers a change moved, removed with their count)
  - Tables (KONZEPT E-101): `attention_org_day` (the starts of a day a person's browsers named, removed after two days), `attention_org_done` (counted by the same job from the same three tables) and `attention_org_done_due` (the marks of these numbers, removed with their count)
  - Tables (KONZEPT E-101): `pr_task_part` and `pr_part_total` (written by the triggers of `pr_involvement` and `pr_link` from the two)
  - Tables (KONZEPT E-101): `pr_same_tag` (what devices name with each link and row, every mark of a link in the audit as `pr.same`), `pr_same_part` and `pr_same_total` (written by the triggers of `pr_same_tag` and `pr_task_part` from the two)
  - Tables (KONZEPT E-101): `wg_merge_constraints_state` (written by the triggers of `event` and `wg_merge_constraints` from the two; what the admins were told is in `notification`, what was taken up again in `merge_request`)
  - Tables (KONZEPT E-101): `community_reader` (written by the triggers of `community_member` and `community_message` from the two; `14-community.md` §2.1)
  - Tables (ADR-4570): `subscription_overview` (computed by the job `subscriptions.overview` from the subscriptions of a person, their readings and limits, `urgency_figure`, `urgency_hold` and the sums of `subscription_usage`)
  - Tables (ADR-4753): `ops_item` (stored by the jobs `ops.collect`, `ops.sources`, `ops.alerts` and `ops.log_access` from `device`, `device_presence`, the newest samples, `ops_source`, `ops_report`, `alert_state` and the hub's own environment)
  - Tables (ADR-4754): `alert_state` and `alert_input` (computed and measured by the job `alerts.evaluate` from the hub's own figures, `device_presence` and `metric_sample`; the job `alerts.connections` computes the rows of the rule `agent-runner-hub-disconnected` in `alert_state` from `device_presence` as well)
  - Tables (ADR-477): `task_figure` (computed by the job `consumption.task_figures` from `session`, `usage_counter`, `metric_total`, `metric_rollup` and `reservation_counter`)
  - Tables (KONZEPT E-101, contracts/changes/PULLS-LINK-STATES.md): `pr_link_state`, `pr_link_figure` and `pr_link_task_total` (worked out by the job `contexts.link_states` from `pr_link`, `pr_link_watch`, `pr_link_pull`, `core_pull`, `core_repo`, the involvement rows, the auto-merge tables and the open obligations)
  - Tables (ADR-4518): `covered_pull_shown` (worked out by the job `coordinator.next_steps` from `covered_pull`, which keeps its own history)
  - Tables (#5163): `core_repo_worked` (written by the job `coordinator.next_steps` from `core_pull` and the pull requests it worked out, `20270101172000_core_repo_worked`)
  - Tables (ADR-1153, amendment of 2026-12-30): `core_pull_merge_after` (worked out by the jobs `automerge.merge_after` and `coordinator.next_steps` and by the save of a pull request's release from `core_pull_merge_release`, `task_merge_release`, `core_merge_rule` and `core_pull_task`)
  - Tables (ADR-1811): `org_access_totals` (counted again by the job `orgs.access_totals` from `org_member`, `passkey`, `agent` and `browser_session`)
  - Tables (ADR-2032 S3a): `gh_compare` (recomputed by each pass of the job `ghmirror.compare`; each new difference is counted in `gh_count`)
  - Tables (ADR-2032 S3a): `gh_total` (the running totals of `gh_count`, `gh_compare` and the open reasons of `gh_sync_reason`, moved with their rows; `agent-hub ghmirror totals` counts them again)
  - Tables (ADR-1914): `github_quota_row`, `github_quota_order`, `github_quota_page`, `github_quota_phase`, `github_quota_scarcest` (computed anew every ten seconds by the job `github_budgets.quota` from the kept words of GitHub, `github_budget_word` and `github_hub_word`, and the kept hours and minutes)
  - Tables (ADR-108 section 1b): `task_count`, `task_count_closed`, `task_count_key`, `task_count_wg`, `task_count_job`, `task_count_by`, `task_count_by_closed` (counted again by the job `tasks.counts` from `task` and `task_attention`)
  - Tables (ADR-1010 §4a): `cost_day_delta`, `cost_day`, `cost_day_task`, `cost_day_task_hours`, `cost_day_session`, `cost_day_model`, `cost_day_task_model`, `cost_day_org` (summed again by the job `costs.days` from `cost_hour`)
  - Tables ([pull request records](../pull-request-records.md), section "Releases"): `release_todos_due` (the open request of a repository's count, overwritten by every request; the count is in `core_pull.contained_open_todos`, whose changes `core_pull` keeps)
  - Tables ([ADR-2431](../adr/2431-multi-session-routes-place-after-the-answer.md)): `model_retry_due` (the open mark of a model credential write that left tasks, overwritten by every such write; the attempts are in `session`, their transitions and the audit chain)
  - Tables ([ADR-1882](../adr/1882-review-2-prefers-the-accepted-second-program-model.md)): `org_rotation_record` (a record on its way into `credential`, removed after the rotation or after an hour; the rotation is in the audit chain)
  - Tables ([ADR-096](../adr/096-support-release.md) §5): `support_access_due` (the first accesses still to be told, removed once told; each access stays in `support_access`, what was told in `notification`)
  - Tables ([ADR-096](../adr/096-support-release.md) §5): `support_people_due` (the organizations still to be told of a change of the support roster, removed once told; the change stays in `platform_entry`, what was told in `audit` and `notification`)
- Class: `projection`
  - Meaning: rebuilt from an append-only log
  - Tables: `org` (also `platform_access_grant`), `org_member`, `org_member_span`, `org_device`, `wg`, `wg_access`, `wg_device`, `support_release` (from `membership_entry`); `support_person`, `platform_role`, `platform_policy` (from `platform_entry`); `whiteboard_entry` (from the events);
    `report_task`, `report_topic`, `report_sprint_series`, `report_sprint`, `report_scope_wg`, `report_worklog` (from `audit`, by the job `reports.project`, §2.4.13)
  - Tables (ADR-2032 S3a): `gh_repo`, `gh_pull`, `gh_label`, `gh_comment`, `gh_a38_review` (from `github_delivery_raw`, each row naming its delivery in `seq`, rebuilt by the projector itself on an operator's request, `agent_hub.ghmirror.rebuild`, not by `rebuild-projections`; `20261222201947_github_mirror`)
  - Tables (ADR-2032 S4): `gh_check_run`, `gh_status`, `gh_workflow_run` (the same way, cleared and replayed by a rebuild only while the switch `github_mirror_checks_model` is on; `20261223164829_github_mirror_checks`)
  - Tables (ADR-2032 S3b, #2258): `gh_review`, `gh_review_thread` (the same way as S3a's; `20261223234000_github_mirror_reviews`)
- Class: `seeded`
  - Meaning: a migration seeds it; the restore replaces the seeded row
  - Tables: `metric_rollup_cursor`, `prompt_steps_by_time`, `market_price`, `core_branch_rule`
- Class: `cursor`
  - Meaning: a position
  - Tables: `event_audit_cover`, `scope_head`, `device_stream`, `task_counter`, `github_budget_word` (each executor's newest word on a GitHub budget; `github_budget_count` keeps each minute's limit and remaining of the word with the most used -
    the lowest remaining while the limit stays -, `20261212160512_github_budgets`), `github_hub_word` (the hub's own newest word on a GitHub budget; `github_budget_hour` keeps each hour's, `20261227150750_github_quota_shares`), `github_quota_identity` (each GitHub identity's newest hour, only moved forward; same migration),
    `github_app_word`, `github_owner_word` (each executor's newest word on an App's webhook events and on a hooked owner's open pull requests; both `20261212160512_github_budgets`),
    `org_member_span_fill` (the cursor of the one-time fill of the membership spans, `20261215074814_org_member_span`),
    `github_delivery_relay` (the relay's position in `github_delivery_raw`, only moved forward; `20261221213000_github_delivery_raw`),
    `gh_hook_health` (how far a webhook's list of deliveries was compared, replaced by each pass of the ledger job; the gaps stay in `gh_delivery_gap`, `20261222182000_github_delivery_ledger`),
    `gh_position` (the positions of the mirror's projector and comparison, ADR-2032 S3a; `20261222201947_github_mirror`)
  - Tables (V54): `audit_count_cursor` (how far the job `audit.counts` counted the audit, `20261226113000_audit_counts`)
  - Tables (ADR-1191): `audit_verify` (how far the job `audit.verify` verified the audit chain, `20261215151724_audit_verify`)
  - Tables (ADR-2880): `usage_day_fill` (which hours of the token use are in the day rows, `20261226115432_usage_day`)
  - Tables (ADR-906 §7): `report_cursor` (how far the job `reports.project` read the audit chain, `20261219174310_reports`)
  - Tables (ADR-4685): `step_wake_cursor` (up to which transition the job `notifications.wake_steps` looked at the subagents, `20270101012500_step_wake_ends`), `device_ping_turn` (which pings left out of a device's full page it is shown now, `20270101180000_device_ping_turn`)
  - Tables (ADR-4518): `covered_cursor` (up to which stored delivery the job `pulls.covered_repos` took over the names of repositories, `20261230120622_covered_pulls`)
  - Tables (ADR-1316 P8): `pr_link_outcome_compare_cycle` (the newest complete cycle of the job `contexts.pr_outcomes_compare`, `20261223040233_pr_outcome_compare`)
- Class: `additive`
  - Meaning: an update only adds
  - Tables: `usage_daily`, `usage_model_counter`, `token_usage` (ADR-896 §8), `reservation_counter`, `cost_hour` (ADR-1010), `metric_total`, `charge_daily`, `charge_person_daily` (every charge is in `charge`), `credit_account` (every booking is in `credit_entry`),
    `credit_origin` (every change is a `credit_entry` or a `charge_cover`, ADR-1104),
    `referral_earning` (a day row only adds until it is booked; every source is in `charge_cover` or `referral_paid`, ADR-1104), `ui_health_daily`, `ui_health_slot`, `github_delivery_count` (`0100_github_webhooks`), `github_hook_delivered` (a delivery is only added and the newest time only raised, `20261222203238_github_hook_delivered`), `github_budget_count` (counts and holds add up,
    the longer hold and the limit and remaining of the word with the most used win) and `github_budget_window` (sessions are only added; both `20261212160512_github_budgets`), `github_budget_hour` and `github_quota_wait` (counts and waits add up; both `20261221151506_github_capacity`, ADR-1914), `github_call_hour` and `github_task_hour` (requests add up; both `20261221151507_github_breakdown`),
    `github_held_total` (held requests add up, `20261227150750_github_quota_shares`)
  - Tables (ADR-2032 S3a): `gh_count` (the projector's and the comparison's counts per UTC day; `20261222201947_github_mirror`)
  - Tables (ADR-2939): `core_pull_build_hour` (builds and requests add up, `20261227154315_core_pull_build_hour`)
  - Tables (ADR-1191): `audit_piece_window` (positions are only added until its audit row is written, `20261225101500_audit_piece_window`)
  - Tables (ADR-1316 P8): `pr_link_outcome_compare_day` (changes of a kind only add up, `20261223040233_pr_outcome_compare`), `pr_link_outcome_report_day` (the device's items for links the hub booked only add up, `20261223171153_pr_outcome_booking`)
- Class: `kept`
  - Meaning: the hub never deletes or overwrites the row
  - Tables: `github_limit_change` (`20261221151506_github_capacity`, ADR-1914), `operation` (`executor_id` set once with the decision, `20261210111730_central_executor`;
    `boot_key` and `boot_sig` set with the row, `20261216063512_operation_handover`), `session_ping`, `device_request`, `device_response`, `device_enrollment`, `context_start_failure`, `community_epoch`, `community_wrap`, `community_reject`, `platform_key`, `platform_key_wrap`, `renewal_handover` (the confirmation is set once, `20261211140635_renewal_handover`),
    `minted_handover` (the confirmation is set once, `20261215193222_minted_handover`), `support_access`,
    `task_pin` (an unpin sets `unpinned_at`, pinning again adds a row; not append-only, `0096_task_pins`), `task_watcher` (ending a watch sets `ended_at` and `ended_by` once, watching again adds a row; every opened and ended watch is audited as `task.watch` / `task.unwatch`; `20261211180947_work_watchers`), `task_mention` (the writer may only insert; a repeated mention changes nothing;
    `20261211180947_work_watchers`), `work_log` (a void sets `voided_at` and `voided_by` once, an edit adds the log that replaces it, the trigger `work_log_kept` refuses every other change and every delete; every log and void is audited as `task.worklog` / `task.worklog_void`; `20261214072516_work_logs`), `telegram_bot_use` (a removed or replaced bot keeps its row with `removed_at`;
    every change of state, claim, device or counters is audited as `telegram.status` with the values it replaced; `0099_telegram_bot`), `github_hook` (`retired_at` is set by a retire or a rotation, both audited; `0100_github_webhooks`), `github_delivery` (the writer may only insert;
    `0100_github_webhooks`),
    `ops_source` (`retired_at` is set once by a retire, audited; `20261231121540_ops_sources`),
    `gh_delivery_gap` (a gap is appended once and `closed_at` and `closed_by` set once, `reason` changed at most once and with them, to that of a refusal; `20261222182000_github_delivery_ledger`, `20261231101500_github_delivery_gap_reason`),
    `child_prompt` (`accepted_at` or `refusal` set once, `0104_child_prompts`), `child_jobs` (`ended_at` set once, a new run adds a row, `0104_child_prompts`), `ci_handover` (the state only moves forward, `started_at`, the outcome and the cancel set once, every step of a device audited;
    `0105_handed_runs`), `central_certificate` (the writer may only insert, a new certificate adds a row; `20261210111730_central_executor`), `monitor_run` (the outcome, times, counts and sealed parts set once by the report or the sweep, `woke` once;
    `20261211141501_monitor`), `monitor_wake` (`delivered_at`, `delivered_by` or `cancelled_at` set once, `turn_session` with the delivery, `turn_ended_at` and `turn_end_reason` once, the order audited as `monitor.wake`; `20261211141501_monitor`, `20261212065926_monitor_turn_end`), `monitor_notice` (`delivered_at` and `delivered_by` set once, the delivery audited as `monitor.notice`;
    `20261211195311_monitor_notice`), `monitor_message` (`outcome`, `outcome_at` and `outcome_by` set once, the order and the outcome audited as `monitor.message`; `20261217171500_monitor_message`),
    `audit_read_wait` (`chained_seq` set once when the row is appended to `audit`, no DELETE grant; `20261218173012_audit_read_wait`),
    `log_query` (`outcome`, `entries`, `finished_at` set once when the query ends, every attempt audited as `loki.read`; `0106_production_logs`), `job_memory` (the writer may only read and insert, a repeated item of the same job changes nothing, no job prunes a row;
    `20261210090918_cpu_health`), `access_decision` and `access_observation` (the writer may only read and insert; `20261210100509_access_decisions`, `20261210100510_access_limits`), `access_limit` (`ended_at` set once by a newer fact, a new limit adds a row; `20261210100510_access_limits`)
  - Tables (ADR-2032 S3a): `gh_sync_reason` (`closed_at` and `closed_seq` set once by a newer fact of the object, by a rebuild's replay that writes the object's fact for its `failed` and `field_missing` reasons, or as it is recorded for a reason of kind `delivery`; `20261222201947_github_mirror`)
  - Tables (ADR-2032 S4): `gh_sync_reason` of S4's kinds is closed too by a rebuild's replay that writes the object's fact, for every reason of its own and earlier deliveries (`store.REPLAY_CLOSE`; `20261223164829_github_mirror_checks`)
  - Tables (ADR-2032 S3b): the reason `moved` of a repository's row is closed too by a rebuild's replay that writes the row's fact as new or newer, up to the replayed delivery (`store.REPAIRED_MOVED`; `20261223224127_github_mirror_owner`)

Every other table is append-only ([AO]).
The catalog test `tests/platform/hub/storage/test_history.py` compares
`HISTORY`, `ARCHIVED`, `EXEMPT` and the append-only tables with the migrated schema and its triggers, and its static
guard fails for a `DELETE FROM hub.<t>`, an `ON CONFLICT … DO UPDATE` or a `SET <col> = NULL` in `src/agent_hub`
whose table none of them covers, and refuses a `DELETE` or `SET <col> = NULL` on a table of the classes `kept` and
`additive`.
Outside the tables: the content of deleted community messages and the stored
recordings of rule [E-46](../KONZEPT.md#e-46) (`hub.prune_terminal`, `hub.prune_browser`; the owner decides between
E-46 and E-66), refused `session.terminal` events and the intermediate frames of the live browser in memory, the reset
of an expired agent handover (a secret), the restore (it writes only into an empty database; its one `DELETE` removes
seeded rows) and the one-time data changes of the past migrations 0022, 0054, 0065, 0076, 0089, 0092 and `0102_github_delivery_sealed` (it drops plaintext columns `04-crypto.md` §7 does not allow the hub).
Outside the tables as well, by the owner's decision of 2026-12-15: the event contents of before 2026-12-14
(`hub.prune_event_contents`, each with a placeholder in `event_removed`).
And by [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md): `session.hook` and `platform.read` events after 14 days (`hub.prune_expired_events`) and the archived context chunks after 72 hours (`hub.prune_context_archive`).

**Export** (`agent_hub.backup.tables`): every keep table is in the backup; `request_nonce` and
`request_nonce_removed` by the owner of their key (`NONCE_ROWS`); `ceremony` for the org's users (without a user:
its pairing's user or session, the org of its invitation, a platform invitation's hub-wide, else no export) without its
secrets (zero challenge, zero placeholder `hub_value`, `expires_at` at most the export time); `device_presence` ended at the export at the latest and without
`inbox_drained`, `reported_states` and `worked_at` (NULL; a platform device's drained workgroups and its sessions belong to several orgs, its row is in each of their
exports, the restore compares them, and the columns are read only while a connection lasts) and without `operations_waiting` (NULL; it counts the operations of every org the device serves.
The device lists show it for an offline device as well, and the job `operations.waiting` of the restored hub counts it anew from the operations restored there), its kept rows without these
keys in `old_values`.
A `row_history` row
takes its owner from the old row, else from the new one (a confirmed pairing belongs to its new user); `hub` only
where the trigger names a hub-wide table; a row without any owner is stored with kind `none` and goes into no export
(KONZEPT part D, E-66 (f)).
`row_history` rows go to the export of the
scope they name (org, its workgroups, users, devices, tasks and sessions); rows of kind `hub` (the hub-wide tables:
the community, the platform's invitations) go into every export.
In the split form of a backup (§3) they go into every org file, since `row_history` is no hub-wide table.
The history of a VM start queue follows its live
rule: only the queues of devices the organization owns, with only the entries that name the organization's own tasks.
The archives follow their live tables (objects by `org_id`, chunks by their archived object, receipts, samples and
rollups by device).
The restore
inserts tables with an identity column (`removed_seq`) with `OVERRIDING SYSTEM VALUE`, keeping the exported numbers,
and moves the column's sequence past the highest (`setval`).
It moves the sequence of the `bigserial` ID of `relay_key` past the highest restored ID the same way.

## 3. Event log format

- Wire and storage format of one event: `04-crypto.md` §4.3.
  The hub stores `header_text` exactly as received
  (canonical) plus extracted columns; `ct` and `sig` as bytes.
- Order: `scope_seq` per scope (org or workgroup), gapless, assigned at receipt.
  Readers keep one cursor per
  scope.
  There is no global order across scopes; UIs merge by `(ts, scope_seq)`.
- Event bodies per kind: `03-api.md` §10 and `contracts/events/<kind>.json`.
- Export/backup: `agent-hub export --org <id>` writes JSON Lines `agent-hub-export-v1` (header line, log
  entries, wraps, events, credentials metadata, signed trailer) with the export writer form of `record/export.py`;
  restore is into an empty database only.
  Besides every row of the org and of its principals, each org export
  holds the hub-wide single chains complete – platform log and the whole audit chain with checkpoints, including
  other orgs' entries – so it is an operator backup, not an org data takeout (DR-01 decision 1,
  `runbooks/export-restore.md`).
  In the split form of a backup the hub-wide file holds them instead.
  An org file of the split form stays an operator file, not an org data takeout: it still holds the platform devices, the platform invitations, the hub's request nonces, the `row_history` rows of kind `hub` and the rows of principals of several orgs.
  Split form of a backup of every org (`runbooks/export-restore.md` §1a): `agent-hub export --split --out-dir <dir> [--org <id> …]` writes, from ONE `REPEATABLE READ, READ ONLY` snapshot while the hub runs, `hub-wide.jsonl` and `org-<id>.jsonl` of every named org (every org when none is named) into a directory that exists only once every file is complete.
  `hub-wide.jsonl` holds the tables every self-contained export selects completely once, as `agent-hub-export-hub-wide-v1` (header `format`, `exported_at`, `hub_key_id`, `schema`, `platform_head`, `audit_head`, `orgs`; the rows; a trailer `trailer`, `rows`, `sha256`, `signature`, the signature over `agent-hub-export-hub-wide-v1`, the hub key ID, the rows and the digest).
  Its `orgs` are the sorted IDs of the orgs of the backup.
  An org file of the split form leaves those tables out; its header ends with `hub_wide` `{"sha256","rows"}`, the trailer digest and row count of its hub-wide file.
  Restore takes the org files with their one hub-wide file and refuses a missing, second or other hub-wide file; nothing is left out, and the audit chain is complete in the hub-wide file.
  It refuses a set of files without an org the hub-wide file lists, or with an org file of the split form it does not list (`file:org_missing`).
  A hub without any org has no split backup (`failed org`): the platform devices, the platform invitations and the hub's request nonces go only into org files, so a hub-wide file alone is no whole backup, and restore refuses one no org file names.
  Required for disaster recovery tests (`07-testing.md` §5.6).

## 4. Runner store (PostgreSQL schema `runner`, local cluster)

Cluster managed like `agent_cli.pg` (loopback only, own port in `$AGENT_RUNNER_HOME/pg/port`), except that it accepts
only the role `agent` with the cluster's own password (`scram-sha-256`, password file `$AGENT_RUNNER_HOME/pg/pgpass`,
`05-runner.md` §1.4).
Identity is kept outside the database in `$AGENT_RUNNER_HOME/device.json` (`device_id`, `kind`, `hub_url`,
`hub_key`, `enrolled_at`) and `$AGENT_RUNNER_HOME/keys/device.key` (`{"kem","sig","v":1}`, 0600) so a database
wipe never changes the identity (legacy rule).

- Table: `scope_key`
  - Columns: (`scope`,`scope_id`,`epoch`) PK, `scope` CHECK in (`org`,`wg`,`cred`,`platform`), `key_ct` bytea (AES-GCM under the storage key), `source` CHECK in (`package`,`wrap`,`former_agent`,`platform`), `created_at`, `wrapped_by` uuid NULL, `wrapper_seq` bigint NULL (both set or both NULL)
  - Notes: `wrapped_by`, `wrapper_seq`: the platform device that sealed a user's `CK` for the platform key and the platform-log `seq` of its certification (scope `cred`, source `platform` only;
    the device drops the key once that certification is no longer valid, also after a new certification of the same device, ADR-470, runner migration `0065_scope_key_wrapper`, which deletes such keys stored before it so that they are taken again with their wrapper)
- Table: `log_entry`
  - Columns: (`org_id`,`seq`) PK, `entry_text`, `entry_hash`
  - Notes: verified copy; `log_head` (`org_id` PK, `seq`, `hash`)
- Table: `platform_log_entry`
  - Columns: `seq` PK, `entry_text`, `entry_hash`
- Table: `outbox`
  - Columns: `origin_seq` bigint PK (gapless but for a hole a conflict leaves, `05-runner.md` §2.3, `pg_advisory_xact_lock(742180201)` + `MAX+1`), `item_kind` CHECK in (`event`,`session_transition`,`vm_state`,`operation_transition`,`usage`,`quota`,`metrics`,`audit`,`wrap`) (= `contracts/enums/outbox-item-kinds.json`;
    the kinds added later are listed in `03-api.md` §6.1 - among them ADR-631's `session_release`, runner migration `0072_session_release_item`, and `child_prompt`, `0073_child_prompt_item`), `body_ct` bytea (item body as plaintext JSON encrypted with the storage key), `sealed` jsonb NULL (for `event`: the sealed event, stored at the first push attempt and reused for every retry;
    replaced only after `status:"reseal"`; for a divided `runtime` item: its combined body until the other measurements follow, `05-runner.md` §2.3), `created_at`, `pushed_at` NULL, `task_tag` bytea NULL (the SHA-256 of a prefix and the task of an `event` item, `taskseal.tag`; migration `0083_sealed_results`, also in `outbox_held`).
    An event of a task keeps its body and its sealed event sealed with the task's key as well, only its header in the clear (`agent_runner.taskseal`, ADR-776 §2a)
  - Notes: operation registrations, credentials and device responses use their own endpoints (`03-api.md` §6.1), never the outbox; after a store wipe numbering continues at `last_origin_seq + 1` from `GET /v1/device/state`; acknowledged items older than 1 h are deleted (a prefix only, the newest item stays; KOR-03, `05-runner.md` §2.3);
    events that cannot be sealed yet wait in `outbox_held` (ADR-047)
- Table: `sync_state`
  - Columns: `key` PK, `value`
  - Notes: `pushed_origin_seq`, `hub_ws_last_connect`, `outbox_asked` (the `runtime` item the runner asks the hub for and whether it met a conflict, `05-runner.md` §2.3),
    `outbox_narrowed` (the last number of a push of several items that met a conflict, until that is settled),
    `outbox_unproven` (the end of the open range: the hub's position when the receipt of an item in conflict was missing, until the stop that follows; a new item gets a number behind it, `05-runner.md` §2.3),
    `outbox_aside` (the former numbers of the items of that range that were moved behind it, in their order there; removed with it),
    `outbox_numbering` (counted up by every renumbering that moved or took away a numbered item of the outbox, `sync.outbox.position`), `workvm_proof_request` and `workvm_proof_result` (`13-work-vm.md` §6)
- Table: `inbox_cursor`
  - Columns: `scope_id` PK, `scope_seq`
- Table: `inbox_start`
  - Columns: `scope_id` PK, `start_seq`, `begun_at` (runner migration `20261216093000_inbox_start`)
  - Notes: the present position at which the device began a workgroup scope it got for the first time (ADR-538 §6a, `05-runner.md` §2.3); events at or below it are fetched only as named.
    No row: the scope was pulled from its start.
- Table: `inbox_begin`
  - Columns: `scope_id` PK, `scope_seq` (runner migration `20261225021500_inbox_begin`)
  - Notes: the last position a begin of a workgroup scope handled that has not ended, written with that event's consumers and deleted when the scope gets its cursor (ADR-538 §6a, `05-runner.md` §2.3).
- Table: `golden`
  - Columns: `version` PK, `lima_name`, `claude_version`, `guest_version`, `image_digest`, `built_at`, `state` CHECK in (`building`,`ready`,`retired`), `guest_changes` text[] default empty (runner migration `0058_golden_guest_changes`),
    `program_versions` jsonb default empty: the pinned version of every further agent program in the image, which its sessions report (runner migration `20261228220653_golden_program_versions`)
  - Notes: `guest_changes`: the names of the guest contract changes of the golden's guest (`src/agent_guest/contract_changes/`), which the gates after guest 0.32.0 ask for (ADR-491); empty for a golden of the former rule
- Table: `vm`
  - Columns: `id` PK (`vm-<8 hex>`), `lima_name` UNIQUE, `golden_version`, `wg_id` NULL, `org_id` NULL, `state`, `control_token_hash`, `cpus`, `memory_mib`, `created_at`, `assigned_at`, `last_session_at`
  - Notes: several live VMs per workgroup and device (ADR-075 §4; the former partial UNIQUE index on `wg_id` is dropped by runner migration 0018); a VM belongs to one workgroup for its life
- Table: `session`
  - Columns: `id` PK, `task_id`, `org_id`, `wg_id`, `vm_id`, `parent_id`, `depth`, `uid` int, `state`, `claude_session_id`, `model_access`, `model_id`, `credential_owner`, `created_at`, `ready_at`, `ended_at`, `last_prompt_at`, `boot_key` text NULL (runner migration `20261211140332_session_boot_key`)
  - Notes: `boot_key`: the public X25519 key (43 base64url characters) the session's guest named in the answer to its newest start or resume (`03-api.md` §7.1, `04-crypto.md` §4.15b, ADR-538 §3); NULL for a guest without a boot key (a golden before the guest change `ADR-538-P3-boot-key`), whose session keeps the former path, and until that answer is there.
    The runner opens nothing with it
  - Notes: `failure_reason` text NULL (runner migration `20261215151501_subagent_retry`): the failure reason of a session that ended `failed` (`sessions.events.fail`); NULL for every other session.
  - Notes: `failure_detail` text NULL (same migration): for a start refused for capacity the refused resource (`details.capacity`, e.g. `disk`); a parent's `get_subagent_result` names both (`subagents.retries`).
  - Notes: `retry_decided` text NULL CHECK in (`attempt`,`none`) (same migration): the hub's decision about a child refused for capacity, kept once the device first saw it in `refused_children` (the hub lists it while the child's parent has not ended); NULL: not decided yet.
  - Notes: the same runner migration adds `remote_child.retry_of` uuid NULL: for the hub's next attempt of a child a device refused for capacity, the first child of the chain, the session ID the parent holds.
    Runner migration `20270101220501_remote_child_end_ping` adds `remote_child.end_ping` uuid NULL, the ID of the `subagent.finished` ping the child's end was first told with, which every later ping of that end repeats, also after a restart of the daemon.
    It also adds `remote_child.stop_asked` boolean NOT NULL DEFAULT false, whether the parent asked for the child's stop (`subagent.stop`): such an end is never told as a release.
    Runner migration `20270101220502_remote_child_end_release` adds `remote_child.end_release` boolean NULL, whether that end was told as a release, kept with `end_ping` and sent with it by every later ping of that end; NULL until the end is told, and for an end a runner before this migration kept.
  - Notes: `held_holder` text NULL (runner migration `20261223180457_session_held_holder`, ADR-1882 amendment): the holder of the session's credential - `entry:<name>`, `owner:<owner ID>` or `owner:<owner ID>:<record ID>`, `relay` -, never a secret.
  - Notes: `held_holder` is written once a delivery succeeded and, while the value is empty, also before a delivery; it is empty only when the guest provably holds nothing, and NULL when it is unknown (a session provisioned before the migration).
  - Notes: `held_access` text NULL (runner migration `20261223201504_session_held_access`, ADR-1882 amendment): the access kind of the credential `held_holder` names, written in the same statement (`model.access.keep_held`).
  - Notes: the runner migration `20261224013500_session_held_holder_backfill` (#2371) fills both only where `held_holder` is NULL and the session is in no final state: `entry:<file name>` and `subscription` for a session in `runner.operator_binding`, else `owner:<credential_owner>` and its `model_access` for a session of the first program with an owner and a known kind.
  - Notes: `held_backfilled` boolean NOT NULL default false (same migration): true for a holder that migration filled, a guess, since a NULL row may be one whose change of the holder was cut off; a delivery the guest took or a withdrawal it took clears it (`model.access.keep_held`), and a failed delivery of a holder still marked withdraws the access (`credential_undelivered`).
  - Notes: `served_record` text NULL (runner migration `20261227103522_session_served_record`, ADR-1882 amendment): the ID of the subscription record the last carried out access order names or was opened from; neither written nor read any more, since a `usage` item names the record its own request was served by (`model.served`).
  - Notes: `held_records` text[] NULL, CHECK of at most 40 entries, default empty (runner migration `20261227150500_session_held_records`, ADR-103 §1): the subscription records the session may have been served by - the one of every credential, written before its delivery, in the relay form the one of every order this device saw (`model.served.note`, `note_order`).
    Besides record IDs it holds the marks `none` (an access without a record), `unknown` (a record this device cannot name; also once more than 32 entries came together) and `relay` (the relay form); never a secret.
    NULL: a session from before the migration, whose earlier records are not known; `model.served` derives them only while the session still runs on its first access order.
  - Notes: `held_access` is NULL while the kind is not known: before a subagent's in-place switch of the kind of the same holder is confirmed, for an unknown or empty holder, and for a session provisioned before the migration.
- Table: `session_question_rule` (ADR-2194, runner migration `20261223111312_session_question_rule`)
  - Columns: `session_id` uuid PK, `reasons` jsonb NULL (CHECK an array), `pending` jsonb NULL (CHECK an object `{reasons}`), `updated_at` timestamptz default `now()`
  - Notes: per main session of this device, the reasons of the hub's question rule of the newest start the guest accepted (`question_rule` of the device state), or NULL when that start handed none.
    `pending`: the rule of a start the runner prepared and has not seen accepted (written by every start, also of a resumed session); `reasons` changes only on the guest's `sandbox_ready` record.
    Since #2335 `reasons` becomes the rule the runner stored with the start the guest acknowledged (`session_question_attempt`), only an attempt of the form the acknowledgement has: a guest with the change `WORK-THROUGH-HANDOVER` names that start's attempt, a guest with `WORK-THROUGH-ACCEPTED` alone names a rule, an older guest names neither.
    `pending` stays only while a start prepared later is still outstanding; it is never promoted by itself, and an acknowledgement that matches no outstanding attempt in its form changes nothing and is logged (`runner.rules question_ack_unmatched`).
    A record that names neither acknowledges the newest outstanding attempt only when that one is of the form `none` (a documented limit of a guest with `WORK-THROUGH` alone: a lost answer followed by a changed retry can promote the newer rule, in both directions).
    The pre-check (`agent_runner.rules.questions.check`) refuses `human.question`, `human.approval` and `person.request` whatever the row says (ADR-2911 as amended by #3282); the row holds no content of the session.
- Table: `session_turn` (#2310, runner migration `20261223165530_session_turn`)
  - Columns: `session_id` uuid PK, `turn` bigint CHECK >= 1, `updated_at` timestamptz default `now()`
  - Notes: per main session of this device, the number of prompts the guest accepted (`prompt_accepted`, typed text and platform prompts included); `session.stopped_early` names it as `turn`, and the delivery of an early-stop continuation hands it only while the session is still at that turn.
    Wiped with the task like every table with a `session_id`; holds no content of the session.
- Table: `session_question_attempt` (#2335, runner migration `20261223203015_session_question_attempt`)
  - Columns: `attempt_id` uuid PK, `session_id` uuid, `reasons` jsonb NULL (CHECK an array), `ack_form` text CHECK in (`attempt`,`rule`,`none`), `created_at` timestamptz default `now()`
  - Index `session_question_attempt_session` (`session_id`, `created_at`, `attempt_id`): the session's outstanding attempts, newest first for the match by rule (`agent_runner.rules.questions._BY_RULE`) and for the newest one (`_NEWEST`).
  - Notes: one row per start of a main session the runner prepared and its guest has not acknowledged yet, with the reasons of the question rule that start handed (NULL: none) and the form of acknowledgement its guest gives (`ack_form`, from its changes).
    The form is `attempt` for `WORK-THROUGH-HANDOVER`, which gets the `attempt_id` with the start, `rule` for `WORK-THROUGH-ACCEPTED` without it, and `none` for an older guest.
    A start of the form `attempt` is acknowledged only by its `attempt_id` (`_BY_ID`); one of the form `rule` only by the rule it handed, the newest such one (`_BY_RULE`); one of the form `none` only by a record that names neither while it is the newest outstanding one (`_NEWEST`).
    The acknowledged attempt and every older one of the session go when its rule becomes `session_question_rule.reasons`.
    Wiped with the task like every table with a `session_id`; holds no content of the session.
  - Statements: `_BY_ID` reads one row by the primary key; `_BY_RULE` and `_NEWEST` read the newest row of one session with `LIMIT 1` along the index; `_SETTLED` deletes one session's rows up to one row, along the index.
- Column: `platform_prompt.refused_at` timestamptz NULL (#2335, runner migration `20261223213040_platform_prompt_refused`)
  - Notes: when the runner applied the guest's `prompt_refused` (any reason) of a prompt it wrote that the guest had not accepted (`agent_runner.credentials.acting.prompt_refused`).
    Only a refusal that names the attempt bound with the prompt (`notice_attempt`) sets it, or any while none is bound; one that names none also sets it for a bound continuation.
    A new hand-over of the same prompt clears it, except of a bound continuation registered again and of a prompt with jobs of the coordinator (`acting.continuation`).
    The latter keeps it until its next registration is about to go (`notices.delivery._SEND`), and gets it back when the guest does not take that one (`_BACK`, #5236).
    A refusal of the same session read in between is kept in the runner's memory (`acting.RETRIES`) and stored by `_BACK` as well, which then wakes the fetch.
    It counts only once it is committed: it writes the row without changing a value (`acting._REFUSED_BEFORE`), and `_LOCK` reads whether the row has that version (`xmin`).
    That registration keeps all its jobs until the answer when the refusal was of a bound attempt, because the guest holds nothing of that list (`agent_runner.notices.delivery._keeping`, #5229).
    While none was bound the guest may hold a later registration than the refused one, so only the jobs both lists name are kept.
    When the guest then answers `id_conflict` or `state_conflict`, it may hold or have accepted one (`HOLDS`): `_BACK` then clears the refusal and binds the attempt of the refused registration, which no refusal names, so the jobs wait (`pending`).
    When only the reply to the commit of `_BACK` was lost, it runs once more: a refusal the row carries while that attempt is bound already stays, as it was read since.
    The hand-over of an early stop's continuation is settled `held` by it (`agent_runner.notices.delivery.settled`); the row goes with the task's wipe as before.
- Columns: `platform_prompt.notice_id` uuid NULL, `notice_covers` uuid[] NULL, `notice_turn` integer NULL, `notice_not_before` timestamptz NULL, `notice_registered_vm` text NULL, `notice_attempt` uuid NULL (#2335, runner migration `20261223213040_platform_prompt_refused`)
  - Index `platform_prompt_notice` (`created_at`, `prompt_id`) WHERE `notice_id` IS NOT NULL: holds only the bound continuations.
    GIN index `platform_prompt_jobs` (`notice_covers`), `fastupdate` off, WHERE `notice_covers` IS NOT NULL (runner migration `20261231234915_platform_prompt_jobs`): the prompts that hold a job, by the job.
    It replaces `platform_prompt_covers` (`session_id`) of `20261231110130_platform_prompt_covers`, whose reads grew with the prompts of the session.
  - Notes: the hub's notice an early stop's continuation answers, with the notices it covers and the turn it answers, bound to that continuation's platform prompt before its registration goes to a guest of `CONTINUATION_TURN` (`agent_runner.notices.delivery.hand`).
    `notice_covers` alone, without a `notice_id`, is the list of jobs a prompt of the coordinator holds, written right before its registration goes to the guest (`_keeping`, since 2026-12-31).
    After a restart of the runner between the hand-over and its report exactly these jobs are reported delivered (`taken`), so none is handed a second time.
    While such a prompt is neither accepted nor refused, a prompt with another ID that holds one of its jobs waits (`pending`), at most `PENDING_S` (15 minutes) of the session's rest, added up over its turns, because the guest may have lost it.
    Its acceptance or refusal sends `NOTIFY runner_notices` in the transaction that stores it (`agent_runner.notices.session_state`), which wakes the fetch after the commit.
    A registration again with another list keeps only what both lists hold until the guest answers, or the whole new list when the refusal of the attempt bound before was read: with `2xx` it holds the new list, with a refusal other than `state_conflict` (as `id_conflict`) the list kept before (`_keeping`).
    Without such an answer the shorter list stays until the acceptance names the registration the guest took (`notice_attempts`), and a job only one of them names is not held back.
    An answer that could not be stored stays in the runner's memory (`Memory.unstored`) and is stored before anything else is handed (`_store_answers`).
    A new prompt of the coordinator is stored with an empty list, which says that nothing of it was sent yet (`acting.continuation`, `holds_jobs`).
    NULL there is the prompt of an older runner, which may have registered it: only the job that names it counts as its content until the guest answers `2xx`.
    The daemon settles every bound continuation by its acceptance (`settled`) and reports the outcome also after a lost answer of the guest and after its own restart; the binding goes once the hub took the outcome or answered `404`, or the guest refused the registration (`unbind`), and no count of the daemon gives it up.
    `notice_not_before`: the hub's `Retry-After` of a refused report of the bound continuation, honoured also after a restart of the daemon and cleared with the binding.
    `notice_registered_vm`: the VM (`session.vm_id`) whose guest answered the registration of the bound continuation with `2xx`, cleared by a new binding and with the binding (Review 1 of #2335 at 50aa2f6, finding 1).
    Only while it is the session's current VM is the continuation registered again marked `again`, else again as at the hand-over (Review 2 of #2335 at 4872965, finding 2).
    `notice_attempt`: the runner's identity of the newest registration it sends of the bound continuation, written before it is sent - a new one by the hand-over and by a registration once more without the mark, the same one by one marked `again` - and cleared with the binding.
    A new attempt is a UUIDv7 whose time is later than that of the bound one and of every one the daemon's process made before (`agent_runner.notices.delivery._attempt`), because the guest refuses an older one (Review 2 of #2335 at 217e299, point 2).
    A refusal of the guest that names another attempt marks no `refused_at` when it is read (Review 2 of #2335 at 25f020d, finding 3).
    A prompt with jobs of the coordinator, without a `notice_id`, is bound with an attempt of every registration as well.
    To a guest without `COORDINATOR-ATTEMPT` the first registration binds none, and neither does the first after a refusal that was read, as long as none was bound before (`_keeping`, #4786, #5229).
    Once one is bound, only the refusal that names it marks such a prompt; a registration the guest refused itself binds the attempt before it again, with the refusal of that attempt when it was read in the meantime.
    Where none was bound before it and the guest answered `id_conflict` or `state_conflict`, its own attempt stays bound (`HOLDS`, #5599).
    The columns hold IDs, a count and times, no content; the row goes with the task's wipe as before.
  - Statements: `_KEPT` locks and reads, `_LOCK` locks, and `_SEND`, `_BACK` and `_KEEP` update one row by the primary key `prompt_id`, `_TAKEN` and `_PENDING` read the prompts that hold one of the jobs asked for along the partial index `platform_prompt_jobs`, whatever the number of the session's prompts, `_TAKEN` also one row by the primary key.
    `pending` locks the one `session` row by its primary key meanwhile, and `session_state._NOTIFY` reads one row by the primary key.
    `_BIND`, `_UNBIND`, `_WAIT`, `_REGISTERED` and `_UNDECIDED` update one row by the primary key `prompt_id` (`_UNDECIDED` binds the attempt only while the binding is undecided and returns the row); `_CONFIRMED` reads one row by it; `acting.prompt_refused` locks and then updates one row by it, with `_REFUSED_BEFORE` once more by it.
    `_BOUND` reads at most `BOUND_LIMIT` (100) rows after the last row of the page before, a range of the partial index `platform_prompt_notice` on (`created_at`, `prompt_id`) in its order.
    `_BOUND_LISTED` reads at most the 100 rows the hub's listing names by the primary key `prompt_id`.
    `_DECIDED` reads one `platform_prompt` row and one `session_turn` row, each by its primary key, in one statement.
- Column: `platform_prompt.notice_unreported` uuid NULL (#5303, runner migration `20270101233000_platform_prompt_unreported`)
  - Index `platform_prompt_unreported` (`created_at`, `prompt_id`) WHERE `notice_unreported` IS NOT NULL AND `accepted_at` IS NOT NULL: holds only the accepted prompts with an open report.
  - Notes: the notice of an open pull request the prompt hands, while the hub has not taken its `delivered` (`agent_runner.notices.delivery.STORED`).
    It is written with `notice_covers` right before the registration goes to the guest (`_keeping`); the list then holds the order and the marks of the refused rows its text names.
    Once the guest accepted the prompt, every fetch reports it until the hub took it or answered `404`, listed or not, also after a restart of the daemon (`unreported`, `cleared`).
    A prompt the guest refused or never took reports nothing, and one an older runner handed has no value.
  - Statements: `_SEND` and `_CLEAR` update one row by the primary key `prompt_id`; `_UNREPORTED` reads at most `BOUND_LIMIT` (100) rows after the last row of the page before, a range of the partial index in its order.
- Column: `platform_prompt.notice_attempts` jsonb NULL (#5547, runner migration `20270102012500_platform_prompt_attempts`)
  - Notes: what each registration of the prompt named, until the guest accepted one: a list of `{first, last, covers}` in the order they were sent, where the registrations from the attempt `first` to the attempt `last` named `covers` (`agent_runner.credentials.acting.sent_with`).
    It is written with `notice_covers` right before a registration goes to the guest, for the kinds that keep `notice_covers`, and holds IDs only, at most 20 entries (`SENT_ITEMS`).
    A registration the guest refused leaves the list again, as its attempt is never accepted (`notices.delivery._BACK`).
    Beyond 20 entries the two before the newest become one that names only what both named, so the earliest ones and the newest one stay exact.
    The guest's `prompt_accepted` names the attempt it took: `notice_covers` becomes what the entry of that one names, and the column NULL again (`acting.prompt_accepted`).
    So a refused row that only the retry named is reported although the retry's answer was lost, also after a restart of the daemon.
    A later answer of the guest to a registration still under way no longer changes `notice_covers` then (`notices.delivery._BACK`).
    Without an attempt in the record (an older guest), or without an entry for it, `notice_covers` stays what every registration named.
  - Statements: `_KEPT` reads and `_SEND` and `_BACK` write it with the one row they read and write anyway; `acting._MATCHED` updates one row by the primary key `prompt_id`, once per accepted prompt with an entry.
- Table: `prompt_delivery`
  - Columns: `event_id` PK, `session_id`, `state` CHECK in (`pending`,`registered`,`typed`,`accepted`,`refused`,`failed`,`withdrawn`), `via_agent` bool (the hub reported the author's agent, KOR-46), `updated_at`
  - Notes: `withdrawn`: final, never handed to a guest (ADR-083 §3)
- Table: `operation`
  - Columns: `id` PK, `session_id`, `task_id`, `wg_id`, `type`, `state`, `params` jsonb (plaintext, local only), `result` jsonb (only the reference keys of its type, `operations.records.REFERENCES`), `result_ct`/`answer_ct` bytea (the whole result and answer sealed with the task's key, migration `0083_sealed_results`, ADR-776 §2a), `error_code`, `dedupe_tag`, `attempt`, `created_at`, `updated_at`
  - Keys (runner migration `20261224091000_operation_pull_state`, #2439): partial index `operation_pull_state` (`type`,`lower(params->>'repo')`,`params->>'number'`,`created_at`) WHERE `state` = `succeeded` AND `type` IN (`github.update_issue`,`github.get_pull_request`,`github.get_issue`).
    Partial index `operation_pull_created` (`lower(params->>'repo')`,`result->>'number'`,`created_at`) WHERE `state` = `succeeded` AND `type` = `github.create_pull_request`.
    They serve the rows of each candidate pull request of a reused branch (`contexts.store.pull_of_branch`); `result` of `github.get_pull_request` keeps `state`, and of `github.get_issue` `state` and `pull_request`, in plaintext for it.
    Runner migration `20261230062000_operation_pull_branch` (#4461): partial index `operation_pull_branch` (`lower(params->>'repo')`, the branch a row names, `contexts.store.BRANCH_OF`) WHERE `state` = `succeeded` AND `type` IN (`github.create_pull_request`,`github.get_pull_request`,`github.merge_base`), the candidates of a branch.
    The branch is `params->>'head'` of a creation, `result->'head'->>'ref'` of a read and `result->>'branch'` of a merge preparation.
    Partial index `operation_pull_prepared` (`lower(params->>'repo')`,`params->>'number'`,`created_at`) WHERE `state` = `succeeded` AND `type` = `github.merge_base`, the merge preparations of a candidate.
    Runner migration `20261230131500_operation_pull_seen` (Review 2 of #4461): partial index `operation_pull_named` (`lower(params->>'repo')`, `contexts.store.BRANCH_OF`, `contexts.store.NUMBER_OF`, `task_id`) on the rows of `operation_pull_branch` whose number is a JSON number, the candidates of a branch, one index step per number.
    Partial index `operation_pull_seen` (`lower(params->>'repo')`, `params->>'number'`, `type`, the row's branch, state and head repository ID with '' for none, `task_id`, `created_at`) WHERE `state` = `succeeded` AND `type` IN (`github.update_issue`,`github.get_pull_request`,`github.get_issue`,`github.merge_base`) and a JSON number.
    It serves the rows of a candidate, a long history by its classes (`contexts.store.ENOUGH`).
    Runner migration `20261230234500_operation_pull_unnamed` (follow-up of #4532): partial index `operation_pull_unnamed` (`lower(params->>'repo')`, `params->>'number'`, `type`, the row's state with '' for none, `created_at`) on the rows of `operation_pull_seen` that name no branch and no head repository ID, the rows of a long history the rule reads without their task (`contexts.store._PICKED`).
    Runner migration `20270101094500_creation_post` (follow-up of #5010; it replaces the two indexes of `20270101080000_operation_creation`): partial index `operation_undecided` (`id`) WHERE `type` = `github.create_pull_request` AND `state` = `succeeded` AND `result` has the key `undecided_by`, the undecided finds `operations.creations.settle` judges.
- Table: `creation_post` (runner migration `20270101094500_creation_post`, follow-up of #5010)
  - Columns: `id` uuid PK, `operation_id`, `session_id`, `repo` (`owner/name` in lower case), `head` (GitHub's label `<owner>:<branch>`, the owner in lower case), `base`, `sent_at`, `ended_at` NULL, `outcome` CHECK in (`sent`,`refused`,`opened`,`unknown`), `pull_id` NULL (GitHub's ID, exactly with `opened`)
  - Keys: index `creation_post_branch` (`repo`, `head`, `base`, `sent_at`), index `creation_post_operation` (`operation_id`)
  - Notes: one row per `POST` of `github.create_pull_request`, committed before it leaves the device and ended with its answer; still `sent` when that was lost, and then a proof for its own session only with `ended_at` (`operations.creations`).
    `unknown` is an operation from before the table that may have sent one: its own session claims nothing by it, and a find of another session stays undecided beside it.
    Each one that passed its checks and has no other row gets it, whatever its last failure was, and the rows of before name repository, head and base as the checks passed them to GitHub (runner migration `20270101124537_creation_post_repeated`).
    References only, never content; the rows of a task go with its operations when the task is deleted
- Table: `orchestrator_session` (#5641, runner migration `20270102034527_orchestrator_session`)
  - Columns: `session_id` PK, `marked_at`
  - Notes: one row per session of this device that is or was the user's main orchestrator (`agent_runner.orchestrator.store.mark`).
    It outlasts the row in `orchestrator`, so the session never gets a context checkpoint (`05-runner.md` §17.6), and goes only with the rows of its task.
- Table: `guest_cursor`
  - Columns: `vm_id` PK, `journal_seq`
- Table: `credential_cache`
  - Columns: (`owner_id`,`kind`) PK, `version`, `record` jsonb (encrypted record as stored at the hub)
  - Notes: decrypted only in memory; for `github` the owner's primary record.
    Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §6 (rule [E-62](../KONZEPT.md#e-62), step P6): this table and the other credential tables of the runner store (`github_identity_cache`, `github_minted`, `subscription_cache`, `subscription_generation`, `subscription_renewal`, `login_refusal`, `operator_binding`, `operator_origin`,
    `operator_github_user`, `mailbox_seen`, `access_limit`, `dfx_key`, `dfx_key_issued`,
    `orchestrator_state`, `central_kept_copy`, `central_kept_params`, `central_ended`) and the `scope_key` rows of the scopes `cred` and `platform` are emptied on a runner device of the platform; their functions run in the central executor.
    The rows below describe the state built today
- Table: `auto_merge_attempt` (ADR-695 §10, runner migrations `20261211125621_auto_merge_attempt`, `20261212064007_auto_merge_attempt_settled`, `20261215135430_auto_merge_attempt_unclear`, `20261215223519_auto_merge_attempt_head_sha`)
  - Columns: `id` uuid PK (the attempt ID the hub ordered), `task_id`, `wg_id`, `epoch`, `tag`, `outcome` NULL (`merged`, `refused`, `outdated`), `code` NULL, `created_at`, `done_at` NULL, `reported_at` NULL, `head_key` NULL (43 b64u), `head_sha` NULL (40 or 64 lower-case hex: the head the hub ordered, in the clear, ADR-1316 P5; null for a row written before)
  - Keys: index (`wg_id`, `epoch`, `tag`, `created_at`) WHERE `reported_at` IS NULL; CHECK `outcome` and `done_at` set together; CHECK `code` only with `refused`, or `upstream_error` with `outdated`
  - Notes: since WP-29a a device carries out no attempt and writes a row only `outdated` (`automerge.unbegun`); rows written before are reported and settled as before (05-runner.md §11.5), a row without an outcome `merged` only by a merge of exactly `head_sha` (`merged_now`; without one, never)
- Table: `subscription_cache` (KOR-69, runner migration 0032)
  - Columns: Claude subscription records by ID (encrypted as at the hub, with owner, primary mark and version), and the further `openai_subscription` records of an organization and of a person alike (ADR-1882 as amended on 2026-12-24 and 2026-12-27)
  - Notes: the further subscriptions this device logs in, measures and re-seals (ADR-090).
    The kind stands in the record's header, and every reader names the kind it reads; an owner's primary `openai_subscription` record stays in `credential_cache`.
- Table: `subscription_generation` (runner migration `20261229053100_subscription_generation`)
  - Columns: `id` uuid PK (the record), `began` text NULL, `gone_version` and `gone_ts` (both NULL or none), `changed_at`
  - Notes: for a subscription record of either program that was removed and stored again under its ID: the signed time (`ts`) of the login that began its present generation; no version signed before it is taken again (§10.6 of [05-runner.md](05-runner.md)).
    One row serves `credential_cache` and `subscription_cache`; `gone_version` and `gone_ts` name the latest signed login that left one of them.
    A newer login that gives way to this device's own write over a former version (`cache._stands_in`) is one of them.
    They name the login stored just now instead when the hub serves it once no cache holds the record (`cache.former`).
    The row stays when the record is deleted, because the ID may come back; it holds only an ID, a version and times.
    The task `retention` deletes it 90 days after `changed_at` (the last write, or the last former version the hub served and the device refused), and never while either cache holds the record.
    A release that does not know the table refuses to start on the migrated store (`migration_unknown`, §6), so none ever caches a record past the boundary.
- Table: `central_kept_copy` (ADR-538 §4b point 3, runner migrations `20261216230556_central_kept`, `20261219180336_central_ended`)
  - Columns: `operation_id` uuid PK, `session_id`, `type`, `result` bytea and `gitstate` bytea NULL (sealed to the executor's own device key), `device_id` and `boot_key` (where the copy goes), `due` boolean, `kept_at`, `ended_at` NULL, `version` bigint (from 1)
  - Notes: only in use on a central executor (`agent_runner.central.operations.Kept`): its own copies of the result and git metadata answer of a handed-over operation, never in the clear.
    `due` is true while the post to the hub is still owed; `ended_at` is the first round that found the operation no longer listed in `central.operations`, and the row goes 30 minutes later.
    `version` counts the results kept for the operation; the note of a post changes `due` only on the version that was posted.
- Table: `central_kept_params` (same migration)
  - Columns: `operation_id` uuid PK, `session_id`, `type`, `items` jsonb (the sealed items of a pre-check as they came), `kept_at`
  - Notes: only in use on a central executor; the row goes 30 minutes after it came, or with the end of its operation at the executor (`central_ended`).
- Table: `central_ended` (ADR-538 §4b point 8, runner migration `20261219180336_central_ended`)
  - Columns: `operation_id` uuid PK, `session_id`, `error_code` text (a closed code), `ended_at`
  - Notes: only in use on a central executor (`agent_runner.central.execution.Ended`): an operation the hub routed to it that it ended without running it, written in the transaction of its result event and transition, so it is ended once across a restart.
    The row goes 30 minutes after `ended_at` once a whole list of `central.operations` no longer names the operation.
- Table: `relay_grant` (ADR-538 §3a, runner migration `20261212130515_relay_grant`)
  - Columns: the session grants a central executor issued for the central model relay: grant ID, session, boot key, the SHA-256 of the token (never the token), issued and ended time
  - Notes: only in use on a central executor (`agent_runner.relay.grants`); a grant ends with its session, its boot key or a newer grant the hub lists
- Table: `run_grant` ([ADR-2970](../adr/2970-a-test-run-gets-model-access-through-a-grant-of-its-own.md), runner migration `20261226141211_run_grant`)
  - Columns: `grant_id` uuid PK, `placement_id` uuid unique, `run_key`, `token_digest` bytea (SHA-256 of the token, never the token), `used_tokens` bigint, `issued_at`, `ended_at` NULL
  - Notes: only in use on a central executor (`agent_runner.relay.runs`): the grants of placed test runs; it names no task or session, and a grant ends with its attempt and 90 minutes after its issue.
    `used_tokens` holds the run's whole limit from the moment the grant is served, and what was really used only after the executor stopped in order without a request of the run under way.
- Table: `subscription_renewal` (KOR-71, runner migration 0033)
  - Columns: renewals of further subscriptions not yet confirmed by the hub: the sealed next record version and the sealed record it replaces (ciphertext only)
  - Notes: the device that measures an owner stores the provider's new tokens before it writes them (ADR-092 §2)
- Table: `program_renewal` (ADR-1882 as amended on 2026-12-24, runner migration `20261224224035_program_renewal`)
  - Columns: `id` uuid PK (the record), `owner_id`, `base_version`, `base_record` jsonb, `record` jsonb, `created_at`
  - Notes: the same for the further logins of the second program of an organization or a person, one row per record, so two renewals of one owner never overwrite each other (ciphertext only).
    The pending renewal of a primary record, of either program, stays in `credential_renewal` (runner migration `20261214101500_credential_renewal`, one row per owner and kind), so a rollback of the runner finds it, as long as the release rolled back brought no runner migration of its own (else `migration_unknown`, §6).
- Table: `login_refusal` (ADR-1882, section "Built: the need of every login", runner migrations `20261227214605_login_refusal`, `20261228005000_login_refusal_times`)
  - Columns: `id` uuid PK (the record), `renewed_version` NULL, `renewed_at` NULL, `refused_version` NULL, `refused_at` NULL (set exactly with `refused_version`), `failed_version`, `failed_blocker` and `retry_at` (all three NULL or none)
  - Notes: what a `401` of the usage endpoint already led to, for one version of a login of either program: the version the renewal after it writes, and the version whose `401` settled (`agent_runner.quota.refusals`).
    Both marks hold for 24 h; a `renewed_version` without `renewed_at` was noted by a release that does not know the time, and holds until a reading settles.
    Such a row is always from before the migration: a release that does not know `20261228005000_login_refusal_times` refuses to start on the migrated store (`migration_unknown`, §6), so there is no rollback on this store, and the comment on one in that migration file is wrong.
    The way back is a release that goes forward, or by hand the store from before the release (`pg.before-release`, [platform-release.md](../runbooks/platform-release.md) §2.3), as long as it is still there.
    That restore loses everything the new release recorded, also these marks and the renewals that still wait for their write: such a row is the only copy of a rotated refresh token, so that login has to be done again.
    These readings end marks, always only up to the version that was read:
    - windows end `renewed_version` and `refused_version`;
    - a `403` of a version that no `401` refused ends both as well;
    - a record of the second program that opens but holds no token or no account is not read, and ends both as well;
    - a `401` that settled, and a `403` of the refused version, end `renewed_version` and set `refused_version` to the version that was read.
    A document without windows, a `429` and a failed reading end nothing.
    The mark of a renewal that still waits for its write names a later version, so it stays; it goes when that renewal is given up.
    `failed_version`, `failed_blocker` and `retry_at` keep the platform's last failed own login (`human_check`, `login_failed`, `mailbox_missing`) and its next try through a restart (§11.7 of [05-runner.md](05-runner.md)).
    They end with an own login that worked, and with windows or such a `403` of a newer version, not with those of the same version.
    The row goes once it holds none of the three.
    So the comment in `20261227214605_login_refusal` that a row goes with the next reading with windows is too short; an applied migration file is never edited.
    The row of a deleted record stays, it holds only an ID, versions and a time.
- Table: `github_identity_cache`, `github_selection`, `github_default` (KOR-47)
  - Columns: identity records by ID (encrypted as at the hub, with owner and version); the GitHub identity of each session and its task; the defaults of the organizations and workgroups the device is assigned to
  - Notes: the last answer of the hub is kept, so a restart without the hub never acts with another account (ADR-078 §3)
- Table: `github_enablement`, `github_enablement_known` (ADR-113, runner migration 0055)
  - Columns: the workgroups each company record is enabled for, from `github_enablement` of the desired state; one row in `github_enablement_known` once a hub sent the field
  - Notes: while no hub sent it every company record of the task's organization stays usable (ADR-078); the last answer is kept like the defaults
- Table: `skill_settings` (ADR-433, runner migration 0076_skill_settings)
  - Columns: (`org_id`, `target_id`) PK, `event_id`, `scope_seq`, `author_sig`, `sealed`
  - Notes: the newest verified `settings.skills` event per organization and target (the organization's source or a workgroup's override), kept as received and opened only into memory at a session start
- Table: `device_request`
  - Columns: `id` PK, `kind`, `user_id`, `state`, `updated_at`
  - Notes: local progress of multi-step requests
- Table: `telegram_poll` (ADR-706, runner migration `0077_telegram`)
  - Columns: `owner_id` PK, `session_id`, `session_created_at` (the newest local main session of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed), kept after it ended;
    remembered also while the owner has no cached `telegram_bot` record, so a session that ended before the record came is still served), `record_version`, `record_id` and `bot_id` of the `telegram_bot` record the row belongs to (another record ID - a disconnect and a new connection, also at version 1 - counts as a new record:
    state `unchecked`, nothing confirmed, not `served` until the hub takes a status), `confirmed_version` (the record version whose `getMe` named that bot; `ok` is reported only for it), `linked_version` and `linked_record` (the newest version and the ID of the record this device wrote with a linked account;
    no poll while the cached record is that record at an older version, cleared once it holds that version, is another record or none), `update_offset` (the confirmed `getUpdates` offset;
    0 again when the record names another bot, the lowest ID returned when Telegram numbered the updates afresh after a week without one), `state` CHECK in (`unchecked`,`ok`,`token_revoked`,`conflict`,`unreachable`,`mismatch`), the counters `refused` and `blocked` (0 again for another bot, stopped at `COUNTER_MAX`), `reported_state`, `reported_refused`,
    `reported_blocked` (what the hub was told last), `retired` (the hub refused this device's status: it means another session; `session_id` is then the next local candidate it is asked for, `session_created_at` stays the newest seen), `served` (the hub took a status with `session_id`; the mirror sends only then;
    cleared by any refusal but a `5xx` or `429`, by the daemon's first alignment and when the owner's tasks stop), `updated_at`
  - Notes: the Telegram bridge of the hosted orchestrator (`05-runner.md` §17.8); like the three tables below IDs, offsets, states and counters only, never a token, an account record (the linked accounts stay in the sealed `telegram_bot` record; a row names a Telegram user or chat by its ID only), a code or a text.
    These four tables are on a runner device only because of the deviation from E-62 / ADR-538 named in ADR-706 ("Deviation from E-62 / ADR-538 (open owner decision)";
    KONZEPT part D, row E-62 Telegram-Brücke), which ADR-835 widens by the voice messages the device downloads with the token (`getFile` and the download) and carries in memory, for the one hand-over only, to the orchestrator's guest, which transcribes them offline - these tables hold no audio and no transcript either
- Table: `telegram_update` (runner migrations `0077_telegram`, `20261224161500_telegram_update_kept`)
  - Columns: (`owner_id`,`update_id`) PK, `state` CHECK in (`held`,`delivering`,`accepted`,`uncertain`,`refused`,`answered`), `attempts`, `event_id` NULL (the event ID of its prompt, stored with the first hand-over and used by every later one), `unknown` (once any hand-over had an outcome nobody can tell;
    it never goes back), `owed` NULL CHECK in (`notice`,`link_failed`) (the text a `/start` kept for the bot's pause is owed, decided when it was kept; it never changes), `updated_at`, `kept_at` NULL (since when it is kept for an orchestrator that cannot take it), `told` (the words of the fixed texts its chat got meanwhile)
  - Notes: one row per update not yet confirmed at Telegram, deleted once a `getUpdates` confirmed an offset beyond it, the record names another bot (Telegram numbers updates per bot) or Telegram numbered the updates afresh;
    `held` waits for the orchestrator or, for a fixed text, for the end of the bot's pause, `delivering` is being handed to the guest (found after a restart it is handed over again with the same event ID, so the hub refuses a repeat and no second prompt arrives);
    an `unknown` update that a text ends is `uncertain` with "may not have arrived", never "not delivered" or "not passed on" (`05-runner.md` §17.8 item 3)
- Table: `telegram_out` (runner migration `0077_telegram`)
  - Columns: (`session_id`,`message_id`,`chat_id`) PK, `state` CHECK in (`pending`,`sent`,`blocked`,`failed`), `parts_sent`, `attempts`, `next_at` NULL, `updated_at`
  - Notes: the mirror: one row per assistant message and linked chat; `parts_sent` is stored after each part, so each part goes at least once (a crash between Telegram's answer and storing it sends that part again; `05-runner.md` §17.8 item 4); rows older than 7 days are deleted
- Table: `telegram_notice` (runner migration `0077_telegram`)
  - Columns: (`owner_id`,`user_id`) PK, `sent_at`
  - Notes: the end-to-end notice was sent once into the chat of that linked Telegram account (once per account, not per link)
- Table: `telegram_question` (runner migration `20261211193735_telegram_question`, ADR-993)
  - Columns: (`owner_id`,`bot_id`,`chat_id`,`message_id`) PK, `session_id`, `draft_id`, `kind` (`poll`|`buttons`), `poll_id` (unique per owner and bot), `sent_date`, `texts_ct`, `answer_update`, `closed`, `close_attempts`, `created_at`, `updated_at`
  - Notes: a question of the hosted orchestrator the mirror sent as a poll or as answer buttons, per chat: the question and its options sealed with the storage key (purpose `telegram_question`), the update that answered it first in any of its chats, and whether its poll was stopped or its buttons taken off; pruned after 30 days
- Table: `browser_session` (KOR-44, migration 0028)
  - Columns: `browser_id` PK (`br-<12 hex>`), `operation_id` NULL (implicit open), `session_id`, `task_id`, `org_id`, `wg_id`, `workvm_id` NULL, `state` CHECK in (`open`,`closed`), `seq`, `frame_seq`, `idle_seconds`, `url`, `ready_ms`, `implicit`, `opened_at`, `last_call_at`, `closed_at`, `close_reason`
  - Notes: one open row per session (unique partial index); a row stays open across a lost VM or a restart (13-work-vm.md §13.2); `runner.workvm` scope `browser` holds its VM

`runner.workvm` has the columns `remote_placement` uuid, `remote_target` uuid, `remote_ticket` text and `remote_key` bytea (ML-18, runner migration `20261226224858_workvm_placed`), all NULL for a VM of this device.
A row of a work VM the hub placed on another device names the placement, the target and the ticket, holds the placement's call key sealed with the storage key (purpose `work_call_key`) until it is `deleted`, and has no `slot` (CHECK: exactly the rows without a slot name a placement; 13-work-vm.md §8).
`runner.workvm_placement_end` (`placement` uuid PK, `reason` text, `given_up_at`; ML-18, runner migration `20261227132219_workvm_placement_end`) keeps the end of a placement that has no such row until the hub took it, also over a restart; the row goes then.
`runner.workvm_unheard` ((`workvm_id` text → `runner.workvm` ON DELETE CASCADE, `kind` text CHECK in (`volume`,`resume`)) PK, `message` text, `failed_at` timestamptz, all NOT NULL; runner migration `20261231221100_workvm_unheard`) keeps the failure of a work VM its session did not get for the next call within 120 s, also over a restart (13-work-vm.md §8).
The message is the platform's own sentence with the VM and its device, no content of a session.

`runner.workvm` also has the scope `login` (KOR-73, migration 0039, ADR-100 §3): the browser sandbox of one subscription login, `session_id` = the login request, task, organization and workgroup the nil UUID, teardown reason `login_ended`; it counts for no limit and is not billed.

`runner.workvm` also has the scope `placed` (ML-18, migration `20261226000101_placed_workvm`, `13-work-vm.md` §12.2d): the work VM the hub placed on this device for a session of any device, `session_id`, task, organization and workgroup as the hub's order names them (the session need not have a row here), teardown reason `placement_ended`; it is billed to that session like its other work VMs.
Its column `placement` uuid (ML-18, runner migration `20261227194730_workvm_kept_placement`; CHECK: only in the scope `placed`) names the hub's placement, so a restarted runner finds the disk of a stopped one again; NULL for every other VM.
The column `kept_until` timestamptz (ML-18, runner migration `20261228081500_workvm_kept_until`; CHECK: only with `placement`) keeps until when the hub has that disk kept, as its last answer or order said; NULL while the hub named no time or the VM runs, and then the disk goes only by the hub's word.
The column `disk_proof` text (ML-18, runner migration `20261228101500_workvm_disk_proof`; CHECK: only with `placement`, in (`unstarted`,`ended`,`gone`)) says why that disk may go whatever `kept_until` says: no `started` was sent for the VM, the hub ended the placement, or the instance is confirmed gone; NULL while none of them is known.
The column `started_attempt` text (the same migration `20261228101500_workvm_disk_proof`; CHECK: only with `placement`) keeps the newest attempt whose `started` was sent or that the hub called running, empty for the first start: a time the hub names counts only when it belongs to the stop of that attempt or a later one.
The column `remote_resumed_at` text (ML-18, runner migration `20261227194730_workvm_kept_placement`; CHECK: only with `remote_placement`) keeps the newest resume the hub named for a VM on another device, NULL before the first one.
| `ping` | `id` uuid PK, `session_id`, `kind` CHECK in (`whiteboard.entry`,`subagent.finished`,`operation.finished`), `level` NULL CHECK in (`org`,`workgroup`,`task`) (set exactly for `whiteboard.entry`), `ref`, `created_at`, `sent_at` NULL, `delivered_at` NULL,
`wake` boolean NOT NULL DEFAULT true (`20261210102738_wait_wake`), `hub_id` uuid NULL, `via` NULL CHECK in (`hook`,`tool`) (both `20261231233501_ping_hub_id`) | pings this device hands to a guest:
the durable `pings` of `GET /v1/device/state` and the runner's own `subagent.finished`/`operation.finished` (05 §9); `sent_at` once the guest kept it (unsent rows are resent by reconcile), `delivered_at` once the guest journaled `ping.delivered` or accepted the prompt that wakes the session for the ping;
`wake` false for the end of a child whose VM moved - only a ping with `wake` true may wake an idle main session (05 §9 "Wake");
`hub_id` the ID the hub gave the same end of a subagent's turn, acknowledged together with the row's own (ADR-4685, equal to `id` for a listed ping without one of this device), `via` how the guest delivered the ping;
rows of sessions ended an hour ago are deleted (RUN-14) |

Further runner tables added by later migrations (`profile_event`, `prompt_event`, `workgroup_settings`,
`operation_result`, `metric_pending`, `read_event`, `operator_binding` – the entry of the operator's pool a session's gateway was provisioned from,
its name `sub-<record ID>` only (before 2026-12-27 also a file name): what was carried out, nothing is decided with it; KOR-50 / ADR-081: `access_limit` –
formerly the used-up or blocked subscription accesses of this device; since ADR-818 §10 the hub keeps the limits
(`hub.access_limit`) and the runner neither reads nor writes this table, whose rows stay until the runner's tables
are stripped (ADR-538 §6) -, `model_pause` – main sessions paused by an access order of the hub (kind `wait` with
the hub's `until` and `dfx_choice`, kind `switch`); FIX-02 (migration 0041): `turn_retry` – turns a model rate
limit ended and their continuation (`not_before`, migration `20261210235037_retry_not_before`: the provider's
`Retry-After` after the refusal, before which the continuation is never due while the session stays on that access;
`not_before_seq` the access order the refusal came under, or the first one seen after it when that was not known; only a newer order releases it;
migration `20261231100500_turn_retry_login`: also the turn of a subagent a refused login ended, `stop_error` `authentication_failed`;
migration `20261231162100_turn_retry_class`: `attempts_before` integer DEFAULT 0, how many of `attempts` came before the newest refusals of the class `stop_error`, ADR-4686;
migration `20261231193500_turn_retry_login_attempts`: `login_attempts`, the continuations after a refused login, apart from `attempts`,
and `undecided`, a refused login read before the first device state, which names the hub's schedule;
migration `20270101220500_turn_retry_bounds`: the nullable times `chain_until`, `class_until` and `login_until`, the ends of the continuations by the hub's `within_s`, set with the refusal that begins them, and
`held_until`, the end of a hold behind the answer of another session, which a parent on the device reads like the hub), and the cause `retry` of `platform_prompt`; `dfx_key` – the sealed envelope of an org device's DFX key
per organization, `dfx_key_issued` – the requests an issuing platform device answered; KOR-35: `usage_pending` – the
usage deltas of a session merged over 10 s before they become one outbox item `usage`, counts only, ADR-086; ADR-062 §3 (migrations `20261231130500_billing_item`, `20261231165000_billing_item_sharers`):
`billing_item` – the runtime the meter measured and has not written yet, one row per combined outbox item `runtime` (`body`, with every tick it combines in `ticks`)
with the number of sessions that share its VM (`sharers`),
and `billing_meter.began`, when the meter saw the VM first; KOR-45:
`subagent_instruction` – the instructions of a child session in their order of creation with their acting user and
when each was handed over, accepted and its turn ended, no text, ADR-088 §1; ADR-631 §7 (migration
`0079_remote_children`, `agent_runner.subagents.remote`): `remote_child` – on the parent's device a child the hub
placed on another device, with its session, parent, task, organization and workgroup IDs, the parent's
`subagent.request`, when the device learned of it, the state the hub lists for it and when it ended, one small row per
child kept like `session`, `remote_child_event` – the verified `session.output` events and the marks (`session.status`) with which the child's
device names the instruction a turn began and ended with (`turn_end` for the end mark) of such a child, kept sealed
as received and dropped an hour after the child ended, `child_params` – on the child's device the verified
`operation.params` events of `subagent.request`/`subagent.instruct` of other devices, kept sealed as received, each
dropped a day after it arrived, never while the hub lists its instruction, and `subagent_instruction.requested_model` – the model a
child whose `subagent.request` named a `model_id` started on, kept with its first instruction: on the child's device
for such a child the model `subagents.remote.decided_model` chose (no operation row of the request is there), and for
a local child the model the hub decided for it (`child_model`, which may stand in place of the requested one,
ADR-1882 amendment of 2026-12-23); it is read before the operation's `model_id`, also when no operation row is there,
so a resumed child keeps the model it started on and its model family's week counts (HOT-31; a row of a local child
written before 2026-12-23 holds none and falls back to the operation's `model_id`, while a row of a child placed here
holds the request's model since migration `0079_remote_children`);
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
not open (the links the hub assigns, and those the task continues with `github.merge_base`);
since ADR-1316 P9a (pull request #1965) the branch keeper is gone and only the watch (task `github_pr_watch`, every
`events.TICK_S`) writes the table, `conflict` rows without paths: a conflict row of the tip made after the pull request
was last read `clean` is the same conflict on a new head (only `head_sha` moves); a row of the tip made before that
read, or of another outcome an older runner's keeper wrote, is replaced by the new conflict (new head, `created_at`,
`merge_sha`, `conflicts` and `notified_at` cleared); the watch clears `notified_at` of a conflict row whose notice the
session's agent will not take any more (the session ended, or the notice was withdrawn), and the columns of the
keeper's outcomes stay for the rows an older runner wrote; and the cause
`branch` of `platform_prompt` (also the hub's answer of the moved-target check, a notice of the kind `moved_target`,
ADR-497; since ADR-1316 P9b the hub runs that check, `agent_hub.movedtarget`, and before it this was the answer of the
runner's `github.moved_target`); ADR-497 (migration `0059_moved_target`): `moved_target` - the runner's former record
of that check, no longer read or written since ADR-1316 P9b (the table stays in the device's store): per main session
the last turn end checked for a moved target branch as its reason (the ID of its last assistant message), whether
that check was final, the answers in a row, the pull requests named in the answer and, since migration
`0062_moved_target_turn_start`, the start of the turn the check read and whether a second check confirmed it
(`confirmed`); review
of HOT-43 (migration 0057): the column `workspace_state.artefacts` –
the build artefacts the remembered tree tracks; ADR-776 (migration `0081_task_wipe`): `task_wipe` – one row per task
the desired state named closed whose traces the device has not wiped yet (`task_id` PK, `closed_at`, `state`
`waiting`/`failed`, `reason` a closed code, `attempts`, `next_at`, `learned` `closed`/`gone`), deleted in the transaction that deletes every row
of the schema owned by the task's IDs (`05-runner.md` §6.8), `github_archive_use` (`name` of a kept GitHub archive,
`task_id`, PK both; not written since 2026-12-26, no archive is kept) and `context_blob_use` (`sha` of a blob of the
encrypted blob store, `task_id`, PK both) – the tasks
that used each blob; the wipe of a task removes those no other task used and deletes the task's rows;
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

- Table: `journal`
  - Columns: `seq` INTEGER PK AUTOINCREMENT, `ts` text, `session_id`, `kind`, `body` text (JSON; sealed for a session with a journal key)
  - Notes: append-only by code; rows acked by the runner (`POST /v1/journal/ack`) and older than 24 h are pruned (at start and every 10 min).
    For a session that got a folder key (`fs_key`) the `body` of a kind with content (all but `session.state`, `guest.error`, `usage`, `session.tools_ready`, `session.pr_missing`, `ping.delivered`, `metrics`) is `{"sealed": …}` under the session's journal key, `pending.request`,
    `pending.answer` and `prompt_registry.speaker` are sealed the same way and `prompt_registry.sha256` is keyed with it (`agent_guest.journalseal`, ADR-776 §4): the key lies in the session's encrypted folder (`journal.key`) and comes from the task's key, so the wipe leaves only ciphertext of them
- Table: `session`
  - Columns: `id` PK, `uid`, `token_sha256`, `state`, `workspace`, `claude_session_id`, `created_at`
  - Notes: token compared constant-time against the hash
- Table: `prompt_registry`
  - Columns: (`session_id`,`sha256`) PK, `registered_at`, `used_at` NULL, `speaker` NULL
  - Notes: `speaker`: the sender line the runner registered with the prompt, returned by `prompt.check` with the acceptance (ADR-083 §1)
- Table: `pending`
  - Columns: `id` PK, `session_id`, `kind` CHECK in (`operation`,`query`), `request` text, `state`, `answer` text NULL, `created_at`
  - Notes: MCP calls waiting for the runner; a row unanswered for 1 h is removed (at start and every 10 min) with `guest.error pending_expired` of its session (KOR-02)
    A read or work VM call whose tool's only wait ended without an answer is removed at once with `guest.error pending_unanswered` (PENDING-UNANSWERED).
- Table: `ping`
  - Columns: `id` PK, `session_id`, `kind` CHECK in (`whiteboard.entry`,`subagent.finished`,`operation.finished`), `level` NULL, `ref`, `created_at`, `noticed_at` NULL, `delivered_at` NULL
  - Notes: content-free notices; `noticed_at` when a hook answer carried the notice, `delivered_at` when `get_notifications` returned it (RUN-14)

Journal kinds: `session.state`, `session.output`, `session.tool`, `session.hook`, `session.file`,
`session.terminal`, `session.tools_ready`, `session.pr_missing`, `usage`, `operation.request`, `platform.query`, `ping.delivered`, `platform.read`, `platform.refused`, `metrics`, `guest.error`.
Bodies are defined in `03-api.md` §7.2.
A `session.tool` or `session.file` body is reduced to metadata before it is
written (`agent_guest.contentfree`, owner decision of 2026-12-12, ADR-025 addendum): no file content, command output or
patch ever enters the journal, and the workspace scanner keeps no file contents in memory either (only mtime, size and
digest per file).
On the hub, `hub.event.ref` of such an event is `content-free:1` (§2.3, 03-api.md §10); the events
stored before keep their `ref` and their sealed bodies (E-66: nothing is deleted).
Since the owner's decision of 2026-12-15 those above 8192 sealed bytes are removed by the class `event-contents-2026-12`
(ADR-111 addendum 2026-12-15 on event contents).
The draft pull request watch (`agent_guest.draftpr`, contracts/changes/DRAFT-PR.md)
keeps its per-task state in `guest_meta` under the key `draft_pr:<task_id>` (`{repos: [<owner/name> a main session was
told of], prs: [<owner/name> with a known pull request], journaled: [<owner/name> with a session.pr_missing record],
notices: {<session>: text}}`), not in a table of its own.

## 6. Migrations

- Item: Location
  - Hub: `src/agent_hub/db/migrations/<version>_<name>.sql`: `NNNN` numbered until the switch of ADR-504, then a 14-digit ID (`scripts/new_migration.py`); rules in `agent_hub.db.migration_files`
  - Runner: `src/agent_runner/store/migrations/<version>_<name>.sql` (same rules, `agent_runner.store.migration_files`, a byte copy)
  - Guest: `src/agent_guest/schema.sql` (+ `PRAGMA user_version`)
- Item: Tool
  - Hub: `agent-hub migrate` (owner DSN; refuses superuser and the writer role; `SET ROLE NONE`, `search_path = pg_catalog, pg_temp`; advisory lock `742180100`, 60 s lock timeout)
    A file whose header holds `-- transaction: none` (an index built concurrently) runs after the transaction of the others, statement by statement, under advisory lock `742180105`, taken by asking again every 0.1 s for at most the lock timeout, and stays pending until its last statement ran; it must be safe to run again (`agent_hub.db.migrate`).
    Every run takes that lock before its transaction and holds it to its end, so a concurrent run never takes such a file between another run's commit and its build.
    The header is exactly `-- transaction: none` in the header block, read in the lines PostgreSQL sees (a line ends at `\n` or `\r` only; only spaces and tabs are stripped); a line of any file that holds `-- transaction:` in any other case, spacing or place is refused (rule `transaction_header`).
    Such a file only builds or drops indexes concurrently, so the loader takes an allow-list and refuses everything else (rule `outside`, at load, in `scripts/check_migrations.py` and in `scripts/new_migration.py`, never at a release).
    The whole file, comment lines included, holds only `\n`, the tab and printable ASCII (0x20 to 0x7E): no `\r`, no other control character and nothing outside ASCII, so no line ends otherwise than at `\n`.
    Allowed are blank lines and whole-line `--` comments between statements, and statements that begin with `CREATE INDEX CONCURRENTLY`, `CREATE UNIQUE INDEX CONCURRENTLY` or `DROP INDEX CONCURRENTLY`.
    A statement holds only ASCII letters and digits, `_`, spaces, tabs, line breaks, `. , ( ) = < > ! + - * / : [ ]` and simple strings `'...'` of ASCII letters and digits, `_`, `.`, `-` and spaces whose opening quote follows no letter, digit or `_`; it holds no `--` and no `/*`, its parentheses balance, and its only `;` is the last non-blank character of its last line.
    A file that passes is split exactly as PostgreSQL splits it, as `agent_hub.db.migration_files` argues.
    A migration inside a transaction must not require one outside a transaction, which runs after it in the same run (rule `requires_outside`).
    Only the hub's series takes such files; the runner's store runs every file inside a transaction and refuses the header (rule `transaction`, the series in `migration_files.OUTSIDE_SERIES`).
    A migration of `RECORDED_ONLY` (ADR-111 addendum 2026-12-14) is recorded without running its text, inside and outside a transaction alike.
    The row of a migration of `RENUMBERED`, whose file got another ID after a database had applied it, gets the version and the checksum of the file of today, and its text does not run again.
  - Runner: applied by `agent-runner` at start under advisory lock `742180200`
  - Guest: applied by `agent-guest` at start
- Item: Version table
  - Hub: `hub.schema_version(version bigint PK, name, checksum text, applied_at)`; `agent-hub migrate` widens an `integer` column itself (ADR-504 §3)
  - Runner: `runner.schema_version` (same; created as `bigint`, an older `integer` column widened)
  - Guest: `user_version`
- Item: Rules
  - Hub: forward-only; the applied versions are a set: every applied row needs a file with the same version, name and checksum (`migration_checksum_mismatch`), pending migrations run in version order, a pending number must be newer than every applied version, a pending ID may be older (a late migration); `-- requires: <stem>` headers name an older migration of the same series;
    a migration never edits an applied file; every migration has a test that applies it on the previous schema with fixtures
  - Runner: same, with version and checksum compared and `migration_unknown` for an applied version without a file
  - Guest: the golden image version pins the schema; a new schema needs a new golden image
- Item: Output
  - Hub: one line: `applied <n>`, `unchanged <n>` or `failed <step>`; for the step `files` followed by the rule and every file that breaks it (`failed files: duplicate: 0106_central_executor.sql 0106_production_logs.sql`, both files of a duplicate; the runner's `migration_invalid` still names one file, its error name being a short identifier); never database error text (legacy rule).
    The one exception is a migration's own refusal (SQLSTATE `HM001`, `agent_hub.db.migrate.REFUSED`): its message names only tables and counts, never a value of a row, and the run prints it as `failed migrate: <message>` (for example the rows of `20261223193552_topic_per_org` that more than one organization shares).
    `agent-hub migrate --plan` applies nothing (read-only transaction, no lock, no widening): `plan <applied> <pending>`, and with `--list` each pending version on its own line, a late one followed by ` late` (ADR-504 §9)
  - Runner: same (no plan)
  - Guest: log line

Each series directory also keeps `released.txt` (ADR-504 §4 and §7): a first line `# seed <release>`, then
`<stem> <release>` per migration a release shipped; the release script appends the stems of each release in a pull
request to develop before the cut.
The loaders read only `*.sql`.
A listed migration is never renamed; the repair of a
duplicate on develop (ADR-504 §7) moves only unlisted ones.
`tests/platform/migrations/test_order.py` replays the
release histories of both series from `released.txt` and compares each with a fresh database (ADR-504 §4).
Column
positions can differ between such databases, so no code depends on them: no `INSERT` or `COPY` without a column list,
no `TABLE <name>`, no `RETURNING *` and no star in a list of columns outside a subquery
(`tests/platform/migrations/test_positions.py`, whose docstring lists the forms), and the restore matches rows by column
name (DR-01).

Test databases: `AGENT_HUB_TEST_POSTGRES` (fixture creates `t_hub_<hex>` with owner/writer roles, pattern of
`agent-core/tests/conftest.py`), runner tests use `AGENT_RUNNER_TEST_PG` or an ephemeral cluster (pattern of
`agent/tests/conftest.py`).
