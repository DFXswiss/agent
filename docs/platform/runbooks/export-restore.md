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
In the split form (section 1a) the hub-wide file holds the tables of `HUB_WIDE` (among them the platform log, the platform roles, the rollup cursor and the whole audit chain) once and complete, and the org files leave them out.
The platform invitations, the platform devices and the hub's own request nonces are selected by rules of their own and stay in every org file, also in the split form.
An org export is therefore an operator backup, not a data takeout: never
hand it to an organization's members.
The file is sensitive (metadata of all orgs, member IDs): store it encrypted
with the same care and the same access as a database backup.

Since rule [E-66](../KONZEPT.md#e-66) (the hub does not delete, `02-data-model.md` §2.10) an export also carries:

- the last contact of the org's devices (`device_presence`, exported as ended at the export at the latest, so a
  restored hub counts the device as offline until it connects again; without the workgroups its last pull drained,
  `inbox_drained`, and without what its heartbeats named of its sessions, `reported_states` and `worked_at`, live and in
  its kept rows, as a platform device serves other orgs' workgroups and sessions and these columns are
  read only while a connection lasts; also without the figure of its waiting operations, `operations_waiting`, which
  counts those of every org and is read for an offline device as well: the job `operations.waiting` of the restored hub
  counts it anew from the operations restored there) and the newest VM start queue
  (`device_vm_queue`) only of the devices the organization owns, with only the entries that name its own tasks;
- the anonymous UI health counters (`ui_health_daily` and `ui_health_slot`, hub-wide, complete in every export);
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

In the split form of a backup (section 1a):

- The UI health counters are in the hub-wide file, once.
- The rows of kind `hub` of `row_history`, the request nonces of the platform root and the ceremonies of platform invitations are in every org file, because their rules select by kind or scope and not all rows (`row_history` is no hub-wide table).

### 1a. Split form: the hub-wide tables once per backup

A backup of every organization does not need the hub-wide tables once per organization.
The split form writes them once, with one call:

`agent-hub export --split --out-dir <dir> [--org <org id> …]` writes, into the new directory `<dir>`:

- `hub-wide.jsonl` (format `agent-hub-export-hub-wide-v1`): header, the rows of every table whose rule selects all rows, and a signed trailer with its own row count and digest.
  These tables are `HUB_WIDE` in `src/agent_hub/backup/tables.py`: the whole audit chain with its checkpoints, the platform log, the platform roles, keys and certificates, the community, the price lists and the other hub-wide tables.
  Its header lists the organizations of the backup (`orgs`, their sorted IDs), covered by its digest and signature.
- `org-<org id>.jsonl` for every named organization, or for every organization when none is named: the organization's file without those tables.
  Its header names the hub-wide file it belongs to: the member `hub_wide` with the digest and row count of that file's trailer, covered by the org file's own digest and signature.

The output is one line `exported <file> <rows>` per file.
`agent-hub export --org <org id>` without `--split` writes the self-contained form, exactly as before; the caller chooses the form per call.

**One snapshot, while the hub runs.**
All files of one call are read in ONE `REPEATABLE READ, READ ONLY` transaction, the same isolation a self-contained export uses for its one file.
Their schema, platform-log head and audit head therefore agree by construction, also while the hub keeps writing: rows written during the call belong to no file of this backup and to the next one.
Before its first read the transaction takes an `ACCESS SHARE` lock on every exported table, the self-contained export as well: a table rewrite (`ALTER ... TYPE`, a column with a volatile default, `TRUNCATE`) is not MVCC-safe and would otherwise empty a table the snapshot has not read yet.
No insert, update or delete of the hub waits for these locks.
A statement that needs an `ACCESS EXCLUSIVE` lock waits for the end of the export: `agent-hub migrate` waits at most its lock timeout of 60 s (`LOCK_TIMEOUT_MS` in `src/agent_hub/db/migrate.py`) and then fails with `failed lock`, and the hub's queries on that table queue behind the waiting statement meanwhile.
So no release runs while an export runs; schedule releases outside the backup.
The other direction: a statement that already holds an `ACCESS EXCLUSIVE` lock when the export starts (a migration, a `VACUUM FULL` of `agent-hub storage-reclaim`, a forgotten session) makes the export wait.
The export waits at most 60 s for each such lock (the same `LOCK_TIMEOUT_MS` of `src/agent_hub/db/migrate.py`, long enough to wait out a short maintenance statement), then it ends with `failed lock`, exit code 1 and nothing written, for both forms.
A migration that holds a table late in the export's lock order and then asks for one the waiting export already holds is a deadlock: PostgreSQL ends the side whose `deadlock_timeout` (1 s by default) runs out first, normally the export, which started waiting first (`failed lock` after about a second, not after 60 s); it can also end the migration (`failed migrate`, its transaction rolled back).
Run the backup again after the maintenance statement, or the release again after the backup.
Do not run `agent-hub storage-reclaim` during a backup: the backup holds `ACCESS SHARE` on every exported table for its whole run, so each `VACUUM FULL` waits its lock timeout (5 s) and skips the table, and the hub's queries on that table queue behind each wait ([hub-storage.md](hub-storage.md)).
The snapshot holds back the vacuum of every row deleted or updated after it began, for as long as it runs; such rows are cleaned up once it ends.
The call takes about as long as the per-organization exports it replaces, minus the repeated hub-wide part.
Its memory is bounded as for one export (section 2: blocks of at most 500 rows and about 16 MiB, every line written at once).

**A directory of that name is always a whole backup.**
The files (mode 0600) are written into a private partial directory next to `<dir>` (`.<dir>.<random>.partial`, mode 0700), which is renamed to `<dir>` only when every file is complete.
Each complete file and then the partial directory are written to the disk (`fsync`) before the rename, and the rename before the call ends, so a crash of the host never leaves `<dir>` with files whose data is not on the disk.
Any refusal removes the partial directory and ends the call with `failed <step>` and exit code 1: a full disk is `failed write`, an unknown organization `failed org`, a lost database connection or another database error `failed database`, a table lock the export does not get `failed lock` (also for the self-contained form).
When the `fsync` that writes the new name of the file of `--out` to the disk fails, the call removes that file again and ends with `failed write`; only if the disk also refuses that removal does the complete file stay.
When the `fsync` that writes the new name `<dir>` to the disk fails, the call renames `<dir>` back to its partial name in one step, removes it under that name and ends with `failed write`.
Only if the disk refuses that rename back does the complete `<dir>` stay.
If the disk refuses the removal, a `.partial` directory with a free lock stays, which the next call reports as `failed leftover <path>` or removes with `--clean-leftovers`.
In no case does a directory named `<dir>` hold part of a backup.
A database that cannot be reached ends the call with exit code 3 and a configuration error with exit code 2, also with nothing left behind.
A hub without any organization has no split backup (`failed org`, nothing written): the platform devices, the platform invitations and the hub's request nonces go only into org files, so a hub-wide file alone would be no whole backup, and the restore refuses one no org file names.
A process killed before the rename to `<dir>`, or after a failed parent sync renamed `<dir>` back, leaves at most its hidden `.creating` or `.partial` directory; one killed after the rename and before its end otherwise leaves the complete `<dir>`, a whole backup although the call did not end with exit code 0, and a later call with the same `<dir>` then ends with `failed out_exists`.
One call per parent directory of `<dir>` runs at a time, for calls on one host and a local file system: a second backup into the same parent directory, also under another `<dir>` name, ends with `failed running <path>`.
A call creates its directory empty as `.<dir name>.<16 hex digits>.creating`, takes an exclusive `flock` on it, renames it to `.<dir name>.<16 hex digits>.partial` and holds the lock until its end; only then does it look for the directories of other calls in the parent directory, of any `<dir>` name (`.<name>.<16 hex digits>.creating` or `.partial`).
A nightly backup takes a new `<dir>` name each night, so a call killed in an earlier night (out of memory, a reboot, `SIGTERM`) left its directory under another name; the next call finds it all the same.
A `.partial` directory whose lock is held belongs to a running call and is refused with `failed running <path>`, with or without `--clean-leftovers`; nothing is removed.
A `.partial` directory whose lock is free was left by a killed call, since a call names it so only once it holds the lock: the next call into the same parent directory refuses it with `failed leftover <path>`, because it can be a whole uncompressed backup on a disk that is short already.
A `.creating` directory is empty and may belong to a call that is just starting: a call ignores it while it is younger than one hour (`CREATING_STALE_SECONDS`) or its lock is held, and treats an older one with a free lock as a leftover (refused, or removed with `rmdir`, which never removes a directory that holds anything).
A call stopped that long between creating and locking its directory then finds it gone and ends with `failed partial_gone` before it writes anything.
With `--clean-leftovers` the call first removes those leftovers of every `<dir>` name in the parent directory, each while it holds its lock, nothing else (a symbolic link of such a name is neither followed nor removed).
Keep only backups in the parent directory: `--clean-leftovers` takes every directory of such a name whose lock is free for a leftover of this command.
The self-contained form with `--out` writes `.<file name>.<16 hex digits>.partial`, a file without a lock: a call killed there leaves it, and no call can tell it from the file of a running call, so none refuses or removes it; remove it by hand when no export runs.
`flock` holds only between processes of one host: on a network file system (NFS) a call on another host does not see the lock.
The backup directory of the deployment is a local disk of the hub's VM, so its backups run on one host; do not point `--out-dir` of calls from several hosts at one shared directory.
An existing `<dir>` is refused (`failed out_exists`), also one that appears during the call and is not empty.
A partial directory another process removed before its rename is `failed partial_gone`.
A `<dir>` whose name has the form of a leftover (`.<name>.<16 hex digits>.creating` or `.partial`) is refused (`failed out_dir`), since a later call with `--clean-leftovers` would remove it.
`--split` and `--out-dir` go together and exclude `--out`, and `--clean-leftovers` needs `--split` (`failed out_dir`); an organization named twice is `failed org`, and without `--split` exactly one `--org` is named (`failed org`).
The files are not compressed: the caller compresses them after the call, and needs the room of the uncompressed set for that time.

Nothing is deleted or left out: the split backup holds every row of the self-contained files, each hub-wide row once instead of once per organization.
The audit chain stays complete in one file, from `seq` 1 to its head with every checkpoint, so it is verified and continued as a whole (DR-01 decision 1, rule [E-66](../KONZEPT.md#e-66)).
The saving per full backup is (N - 1) times the compressed hub-wide part, where N is the number of organizations.

Restore a split backup with all its files in one run (section 3): `agent-hub restore --in <org file> … --in <hub-wide file>`.
The hub-wide file lists the backup's organizations, so a set of files without one of them is refused: a restore writes only into an empty database and could not be completed later.
A backup of only some organizations is one made with `--org`, whose list holds exactly those.
The restore refuses, before it inserts anything:

- an org file of the split form that the hub-wide file does not list, or a set of files without an organization it lists (`failed file:org_missing`); a self-contained file of a listed organization counts as given;
- an org file of the split form without exactly the hub-wide file it names, also one of another digest, row count, schema or heads (`failed file:hub_wide`);
- a hub-wide file no org file names (`failed file:hub_wide`) and a second hub-wide file (`failed file:duplicate_hub_wide`);
- a hub-wide row in an org file of the split form, or any other row in the hub-wide file (`failed file:part`).

The hub-wide rows are staged once however many org files there are, and self-contained files restore as before, also together with split ones.

The restore inserts a table with an identity column (`removed_seq` of the archives) with `OVERRIDING SYSTEM VALUE`, so
the exported numbers stay, and then moves the column's sequence past the highest number (`setval`).
It moves the sequence of the one `bigserial` column, the ID of `relay_key`, past the highest restored ID the same way, so the hub's next relay key gets a new ID.

## 2. Export (regularly, and before every risky change)

`agent-hub export --org <org id> --out <file>` with the hub's configuration (writer role, hub signing key).
The file is
written with mode 0600 under a temporary name and renamed when complete; an existing file is never overwritten.
Output `exported <rows>`.
Exit codes: 0 ok, 1 refused, 2 configuration error, 3 database unreachable.
Export every organization (one file each) and keep a database dump of the whole `agent_hub` database beside it
(the dump is the primary backup; the export is the verified, per-org portable form).
For a backup of every organization use the split form (section 1a): one call `agent-hub export --split --out-dir <dir>` writes every file from one snapshot, also while the hub runs.
The files of one restore must
come from one state of the hub: stop the hub, export every organization, then start the hub again.
The split form (section 1a) needs no stop: all its files come from one snapshot while the hub runs, whereas each self-contained file has a snapshot of its own.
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
A scheduled backup passes `--clean-leftovers`, since otherwise one killed call makes every later call end with `failed leftover`.
It treats every exit code other than 0 as a failed backup (1 refused, 2 configuration error, 3 database not reachable).

**Where it runs.**
Run `agent-hub export` and `agent-hub audit verify` in a **container of their own** (a one-off
container of the hub image with the hub's environment and its own memory limit), **never inside the hub's container
or the memory of the hub process**.
The exports run while the hub is stopped (above); `audit verify` may run beside
the running hub, and a long read inside it would compete with the live hub for one memory limit, so that the OOM
killer ends the hub, not only the command.
The split form of section 1a is the exception: it runs beside the running hub, since its files come from one snapshot.
The commands stream: the export reads each table in blocks of at
most 500 rows and about 16 MiB of stored data (a single larger row alone), writes and hashes each line at once, and
`audit verify` reads the chain in the same bounded batches.
Their memory therefore does not grow with the size of the
organization or of single rows (the suite measures a peak below 256 MiB for 2 GiB of large events, for ten times the
number of events, for context checkpoints of 2 MiB chunks and for a long audit chain;
`tests/platform/hub/backup/test_memory.py`).
The suite measures the split form with the large events and with the long audit chain the same way.
Give the container a limit of **at least 512 MiB** (headroom for
the interpreter and the largest single row); more is not needed when an org grows.
Write the file to a volume of the
backup host, not into the container's own file system.

A chunk of a context object whose bytes lie in the hub's store outside the database ([ADR-5846](../adr/5846-the-bytes-of-context-objects-lie-outside-the-database.md)) is exported with its bytes, so the export process needs `AGENT_HUB_BLOB_STORE_DIR` and the directory.
`failed store` means that the bytes of a row are missing or differ, or that the setting is missing; no file is written then.

## 3. Restore

A restore needs no store: a restored chunk keeps its bytes in the database and is read from there.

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
   Before it commits, the restore fills the kept counts no file carries (audit rows, operations, figures of the sessions, open sessions), so the restored hub answers its first requests from them.
   After the commit and the line `restored <rows>` it vacuums and analyses their tables.
   `failed database` means that the database refused the start of the restore: nothing is restored, so repair the cause and run it again.
   `failed vacuum` after that line means that everything is restored; run `VACUUM (ANALYZE)` in the database as the owner before step 6.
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
The one exception are the tables of `rebuild.NOT_PROJECTED` (`hub.alert_input`, `hub.alert_state`, `hub.attention_org_due`, `hub.attention_org_total`, `hub.audit_count_closed`, `hub.audit_count_cursor`, `hub.audit_count_open`, `hub.audit_piece_window`, `hub.audit_prefix_count`, `hub.audit_read_wait`, `hub.gh_delivery_gap`,
`hub.github_held_total`, `hub.github_quota_identity`, `hub.list_total`, `hub.list_total_due`, `hub.model_name`, `hub.operation_count`, `hub.operation_count_delta`, `hub.ops_item`, `hub.org_model_list`, `hub.org_model_list_alive`, `hub.pr_link_figure`, `hub.pr_link_state`, `hub.pr_link_task_total`, `hub.pr_part_total`, `hub.pr_task_part`,
`hub.release_total`, `hub.release_total_due`,
`hub.session_figure`, `hub.session_figure_delta`, `hub.session_open_count`, `hub.session_open_delta`, `hub.subscription_overview` and `hub.task_figure`): no rebuilder derives, deletes or writes them, so the rebuild neither locks nor compares them.
The figures `hub.pr_link_figure` have no foreign key to `hub.wg` for that reason: the rebuild deletes and writes the rows of `hub.wg` again, and the figures stay as they are.
A read that stores its waiting first row and the read log's sweep do not wait for it, and the hub's writer, which may lock none of the others, still runs the rebuild.
The computed costs kept per UTC day (`hub.cost_day_org` and the other `hub.cost_day*` tables) are among them too: the job `costs.days` compares and repairs them itself.
To have an organization's sums built anew by hand, run `UPDATE hub.cost_day_org SET state = 'building', cursor_day = NULL WHERE org_id = '<org>'`; its answers are read from the hour rows until the job is through ([ADR-1010](../adr/1010-cost-monitoring.md) section 4a).
The wait of these writers is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).

### 4a. The GitHub mirror (ADR-2032 S3a)

The mirror's tables (`gh_repo`, `gh_pull`, `gh_label`, `gh_comment`, `gh_a38_review`) are no projection of `agent-hub rebuild-projections`: their own projector rebuilds them, so no hub write waits for it (ADR-2032 section 3.10, amendment of 2026-12-23).
Since ADR-2032 S4 the tables `gh_check_run`, `gh_status` and `gh_workflow_run` are among the mirror's tables and rebuilt the same way.
Since #2258 so are `gh_review` and `gh_review_thread`; their migration requests a rebuild, so the reviews of the deliveries stored before it are projected too.
`agent-hub ghmirror rebuild` (hub environment, like `agent-hub consumption price add`) sets the request on the projector's position and prints one JSON line with the position the projector had; it is audited `ghmirror.rebuild`.
While the switch `github_mirror` is on, the job `ghmirror.project` then empties the mirror's tables in batches of 2,000 rows, forward by key, and replays every stored delivery from the start, one transaction each, up to that position; deliveries after it are projected as new ones.
It empties S4's three tables only while the switch `github_mirror_checks_model` is on as well.
The replay writes the rows and each pull request's event (a copy the first projection wrote stays the one row) and counts nothing.
A replayed delivery that now applies without error closes the `failed` and `field_missing` reasons its object holds up to that delivery - also when its fact is older than the stored one or it is a `label` `created` -, so a rebuild after a fixed error of the projector repairs what that error left; a delivery that still fails keeps its object's reason open, and an open `tie` stays open.
The comparison `ghmirror.compare` pauses until the replay ends, and deliveries stored after the rebuild's start wait for the replay's end too: the replay runs in the live tables, not beside them.
Progress: `agent_hub_github_mirror_rebuild` names the state (`requested`, `clearing`, `replaying`, then `none`); `agent_hub_github_mirror_behind` jumps to every stored delivery when the clearing ends and falls again to 0 as the replay walks.
`agent_hub_github_mirror_lag_seconds` (and the route's `lag_seconds`) jumps at the same moment to the age of the oldest stored delivery and falls with the replay, back to 0 at its end; `agent_hub_github_mirror_differences` keeps its values from before the rebuild until the replay ended.
The alert rule `agent-hub-mirror-projector-late` reads the lag; it is held while `agent_hub_github_mirror_rebuild` names a state other than `none`, so a rebuild raises no alarm.
Duration, measured on a work VM with 1 core and PostgreSQL 16 with fsync on (#2110, three runs): a replayed delivery of the sizes GitHub sends (pull requests 25 KB, comments 12 KB) 0.58 to 0.67 ms on average as one step with its commit, slowest 3.3 ms; the clearing of the timing volume (about 400,000 rows) 204 steps, slowest 4.2 ms, about 400 ms in all, while another transaction holds a snapshot.
For 160,000 stored deliveries that is about 107 s of steps; the job takes at most 500 steps a pass and one pass a second, so the rebuild ends after about six minutes, and every step stays within the default maximum of a statement.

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
