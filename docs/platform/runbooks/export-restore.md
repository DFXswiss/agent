# Runbook: export, restore, projection rebuild, runner store wipe (DR-01)

Scope: disaster recovery of the hub database per organization and recovery of a runner device's store
([02 §1](../spec/02-data-model.md#1-principles) projections, [02 §3](../spec/02-data-model.md#3-event-log-format)
export format, [02 §4](../spec/02-data-model.md#4-runner-store-postgresql-schema-runner-local-cluster) runner identity,
WP-M3-05, E2E-33).

**Status:** the commands `agent-hub export`, `agent-hub restore` and `agent-hub rebuild-projections` are part of the
hub (`src/agent_hub/backup/`, DR-01, decisions `docs/platform/decisions/DR-01.md`).
E2E-33
(`e2e/platform/specs/e2e-33-export-restore.spec.ts`) runs this procedure end to end and is the evidence
that it works; its runs are recorded in the milestone acceptance ([M2](../acceptance/M2.md) onwards).

## 1. What an export contains

JSON Lines `agent-hub-export-v1` of one organization: header line, membership-log entries, the platform-log
reference, wraps, events with `scope_seq` and `received_at`, credential metadata and records of the members,
task/session/operation metadata – **ciphertext and the metadata of 04 §7 only, never plaintext**.
Besides the
org's own rows, **every export holds the hub-wide data complete**: the platform log, the platform roles, the platform
invitations and platform devices, the request nonces, the rollup cursor and the whole audit chain with its
checkpoints – including the audit rows and platform-log entries of every other organization (both are single hash chains; a part could neither be
verified nor continued, DR-01 decision 1).
Since the owner's decision of 2026-12-15 ([ADR-063](../adr/063-audit-completeness-and-volume.md) §6) it also holds the signed anchor of the audit (`audit_anchor`, at most one row) after `agent-hub audit prune-reads --apply` ([hub-storage.md](hub-storage.md) §9).
An org export is therefore an operator backup, not a data takeout: never
hand it to an organization's members.
The file is sensitive (metadata of all orgs, member IDs): store it encrypted
with the same care and the same access as a database backup.

Since rule [E-66](../KONZEPT.md#e-66) (the hub does not delete, `02-data-model.md` §2.10) an export also carries:

- the last contact of the org's devices (`device_presence`, exported as ended at the export at the latest, so a
  restored hub counts the device as offline until it connects again; without the workgroups its last pull drained,
  `inbox_drained`, live and in its kept rows, as a platform device drains other orgs' workgroups and the column is
  read only while a connection lasts) and the newest VM start queue
  (`device_vm_queue`) only of the devices the organization owns, with only the entries that name its own tasks;
- the anonymous UI health counters (`ui_health_daily`, hub-wide, complete in every export);
- the kept rows of `row_history` selected like the live rows they were (the org, its workgroups, users, devices,
  tasks and sessions; the history of a VM start queue under the same rule as the queue), and every row of kind `hub`
  (the community, the platform's invitations) in every export;
- the archives `*_removed` (checkpoints and logs, attachments by the org; their chunks by the archived object;
  receipts, samples and rollups by device; the request nonces, live and archived, by the owner of their key: device keys
  with the device's org, agent and session keys with their user's orgs, an orchestrator pairing's key with its
  session's org, the platform root's in every export, a key of no owner or of no known form in none);
- the passkey ceremonies of the org's users (`ceremony`) without their secrets: the challenge replaced by 32 zero
  bytes, `hub_value` a zero placeholder where it was set, `expires_at` at most the export time and `used_at`
  untouched, so a restored ceremony can never complete; a ceremony without a user goes with the user of its
  pairing or the org of its invitation (a platform invitation's into every export), otherwise into no export;
- rows with no owner at all (an anonymous agent pairing with its network address, its ceremonies and nonces; in
  `row_history` kind `none`) stay in the hub database only and go into no export (KONZEPT part D, E-66 (f)).

The restore inserts a table with an identity column (`removed_seq` of the archives) with `OVERRIDING SYSTEM VALUE`, so
the exported numbers stay, and then moves the column's sequence past the highest number (`setval`).

## 2. Export (regularly, and before every risky change)

`agent-hub export --org <org id> --out <file>` with the hub's configuration (writer role, hub signing key).
The file is
written with mode 0600 under a temporary name and renamed when complete; an existing file is never overwritten.
Output `exported <rows>`.
Exit codes: 0 ok, 1 refused, 2 configuration error, 3 database unreachable.
Export every organization (one file each) and keep a database dump of the whole `agent_hub` database beside it
(the dump is the primary backup; the export is the verified, per-org portable form).
The files of one restore must
come from one state of the hub: stop the hub, export every organization, then start the hub again.
A restore of
several files is refused (`failed conflict`) when the files name different platform-log or audit heads, or when a row
that several files hold (hub-wide rows, rows of a user or device of several organizations) is missing from a newer
file, because a row deleted between the exports would come back.

A release does not export: the way back from a release with a migration is not a redeploy, since the older release
refuses an applied migration it has no file for, and it restores the physical restore point the release takes right
before `agent-hub migrate` ([ADR-618](../adr/618-platform-release-in-minutes.md) §1, which replaces the export of
[ADR-504](../adr/504-migration-ids-instead-of-numbers.md) §8 for this).
An export restores into an empty database
migrated by the older release as well (section 3 of this runbook); events after the export are lost as with every
restore.
Restore matches the members of a row by column name, so an export restores into a database whose columns have
another order.

**Where it runs.**
Run `agent-hub export` and `agent-hub audit verify` in a **container of their own** (a one-off
container of the hub image with the hub's environment and its own memory limit), **never inside the hub's container
or the memory of the hub process**.
The exports run while the hub is stopped (above); `audit verify` may run beside
the running hub, and a long read inside it would compete with the live hub for one memory limit, so that the OOM
killer ends the hub, not only the command.
The commands stream: the export reads each table in blocks of at
most 500 rows and about 16 MiB of stored data (a single larger row alone), writes and hashes each line at once, and
`audit verify` reads the chain in the same bounded batches.
Their memory therefore does not grow with the size of the
organization or of single rows (the suite measures a peak below 256 MiB for 2 GiB of large events, for ten times the
number of events, for context checkpoints of 2 MiB chunks and for a long audit chain;
`tests/platform/hub/backup/test_memory.py`).
Give the container a limit of **at least 512 MiB** (headroom for
the interpreter and the largest single row); more is not needed when an org grows.
Write the file to a volume of the
backup host, not into the container's own file system.

## 3. Restore

Only into an **empty, migrated** database:

1. Stop the hub ([hub-operation.md](hub-operation.md): one process).
2. Create the database, run `agent-hub migrate`.
3. `AGENT_HUB_OWNER_DATABASE=<owner DSN> agent-hub restore --in <file> [--in <file> …]` with the hub configuration.
   The restore checks the chains, hashes and the audit chain before inserting; append-only tables are written with
   the owner role only during the restore.
   With an anchor in the files the restore verifies the audit chain from the signed anchor on without a gap and the rows before it as the anchor sealed them ([ADR-063](../adr/063-audit-completeness-and-volume.md) §6).
   It refuses an anchor whose signature does not verify under the hub key, and a second anchor (`failed verify:audit_anchor`); a checkpoint whose row the anchor's removal took it checks by its signature alone.
   Output `restored <rows>` or `failed <step>`; a non-empty target database
   is refused.
   The files must name the target's applied migrations (`failed schema` otherwise).
   One difference is allowed: a file written while the drop of #1133 stood (`20261214104832_drop_unneeded_archives` applied, `20261214151831_restore_archives` not yet) lacks only the latter, has no archive rows and restores as it is ([ADR-111](../adr/111-bounded-hub-storage.md) addendum 2026-12-14).
   The restore streams as well: it reads each file line by line, copies the rows into staging tables of
   its transaction and lets the database merge and insert them; it verifies events and the audit chain in the same
   bounded blocks as the export.
   Its memory does not grow with the size of the files (the suite measures it with an
   org of large context checkpoints and signed events).
   The same limit as for the export is enough.
4. `agent-hub rebuild-projections --check` – one JSON line; `differences` must be empty.
   Its table comparison reads one
   digest per row through a cursor, so it also works for tables larger than 1 GB.
5. `agent-hub audit verify` – exit 0 (in its own container, §2).
6. Start the hub.
   Browsers and runners reconnect with their stored cursors; a browser that saw a newer log than the
   restored one stops with `log_rollback` for that org – this is correct behaviour (data newer than the export are
   lost) and needs a decision of the org's admins, not a database edit.
7. Runners whose outbox ran ahead of the export: a runner prunes acknowledged outbox items after one hour.
   If the
   restored hub asks it for an item it no longer holds (`origin_seq_gap` with `expected` below its stored range), the
   runner confirms the hub's position (`GET /v1/device/state`), renumbers its remaining items to follow it and reports
   the loss (`runner.alert` `outbox_items_lost` with the count, as a log line and as an audit row); it keeps pushing.
   The lost items are the ones the export does not contain and the device no longer holds.
   No operator step is
   needed, but every such alert after a restore is an expected data loss to note in the incident record.
   While the
   hub's position is not confirmed the runner retries the push (log `gap_unconfirmed`); only a stored item that can
   no longer be decrypted during the renumbering stops the sync (`sync_fatal`, `outbox_corrupt`) – then wipe the
   store (§5).
   With an export older than an hour, runner events pushed after the export can be lost this way;
   restore from the newest export.

## 4. Projection rebuild (without restore)

`agent-hub rebuild-projections` recomputes every registered projection (`<area>/projections.py:REBUILDERS`) from its
append-only sources; `--check` only compares (exit 1 on differences).
Use it after a suspected projection bug; it
never changes source rows.
While the hub keeps running, its one transaction holds an EXCLUSIVE lock on every table that is not append-only, also with `--check`, so every request that writes to one of these tables waits until it ends (`agent_hub.backup.rebuild`).
The wait of these writers is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).

## 5. Runner store wipe

The runner identity lives outside the database (`device.json`, `keys/device.key`), so the store can be rebuilt:

1. `agent-runner uninstall --keep-identity` (stops the service, deletes VMs and the store, keeps the identity), or
   delete only the store directory with the daemon stopped.
2. Install the service again ([runner-installation.md](runner-installation.md)).
   The runner fetches its state: the
   outbox continues at `last_origin_seq + 1` from `GET /v1/device/state`, prompts in `delivered_prompt_event_ids`
   are not delivered again, scope keys are fetched again as wraps, workgroup VMs are recreated.
3. `agent-runner doctor` – no `sync_fatal`.
   An `origin_seq_conflict` means the store was not empty or was restored
   from an old copy: never restore a runner store from a backup, wipe it instead.

Local data that only the runner held (operations' plaintext parameters, local journals) are gone after a wipe;
running sessions end and their tasks continue with a fresh session.
