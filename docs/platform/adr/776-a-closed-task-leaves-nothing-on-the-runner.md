# ADR-776: A closed task leaves nothing on the runner device

Status: Accepted (2026-12-07)
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper is gone, so no scratch directory `op-keeper-*` is made and no merge of it finds conflict paths; the table `runner.branch_keeper`, which the conflict watch keeps, is wiped as before.
Amended by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)) for the target design: the device removes what an agent left at the end of that agent, once its final archive is complete at the hub, and no longer only when the task is closed.
The local cache of the newest checkpoint of an open task falls away with it, because nothing of an ended agent stays on a device.
This decision describes the built state until step 10 of ADR-5806 is merged.
What this decision says about results owed to the hub and about a refused upload, which holds the wipe and is never deleted silently, stays.

- [KONZEPT](../KONZEPT.md): [E-62](../KONZEPT.md#e-62), [Idee 39](../KONZEPT.md#k-idee-39), [§5](../KONZEPT.md#k-5)
- Deviates from DESIGN.md: no
- Summary: When a task is closed, the runner removes everything the task left on its device - store rows, scratch and cache files, the session directories in the guests of its workgroup VMs - once nothing of it runs and nothing of it is owed to the hub, reports it with the audit `runner.task_wiped`, and retries a failed wipe until it succeeds, loudly (log alert, counter and Grafana rule,
  audit `failed`).
  Every local copy of an operation's result or answer - its row, the outbox drafts and their sealed events, the kept `operation.result` events (`operation_result`) and the kept chat (`read_event`) - is sealed with a key of its task, which the wipe destroys, so no copy PostgreSQL keeps of them (dead row versions, WAL, a clone) opens afterwards with any key the device still holds (§2a, §4);
  of a merge's result only the paths, SHAs and marker lines the merge commit is checked against stay in plaintext (§4).
  Every file the runner writes of a task is sealed under a key the task key wraps (§2b).
  The encrypted history on the hub stays.

## Context

- Rule E-62: a runner device is only hardware.
  What a task leaves on it after the task is closed is data the device no
  longer needs: operation results in plaintext (`runner.operation.result`, for example the rows of a `dfx.debug`
  query), prompt and read events, checkpoints in the cache, per-operation scratch with exported workspaces, merge
  preparations, Mac and work VM records.
  Before this decision a closed task's rows stayed in the runner store for good
  (no retention covered `runner.operation`, `runner.session`, `runner.context_object` and most others), and its session
  directories stayed in the workgroup VM's guest for an hour after the final checkpoint, without one for seven days
  (ADR-539).
- What already ends at the close and is reused here: the reconcile step `workvm` deletes the task's work, browser and
  test VMs with their disks at once (`workvm/reconcile.py` `closed_tasks`, ADR-080 §5), the Macs of the task are
  released and erased (`mac/reconcile.py`, ADR-325), the sessions stop (`sessions`), the final checkpoint is taken and
  uploaded (`contexts.checkpoint`), the guest removes an ended session's directories (`agent_guest.sessions`
  `SessionManager._remove`, ADR-539), the retention task prunes acknowledged outbox items (`retention/tasks.py`).
  None of them removed the task's own rows and files.

## Decision

### 1. When

- The desired state names a task closed with `task_closed: true` on its sessions (the flag of ADR-080 §5).
  The
  reconcile step `task_wipe` (order 90, after every step that ends sessions, VMs and operations;
  `taskwipe/reconcile.py`) records it in `runner.task_wipe` (store migration `0081_task_wipe`) and drops the record
  when the desired state lists the task open again (reopened).
- The desired state lists only sessions that have not ended, in workgroups the device serves.
  So the device also asks
  the hub itself (`Wiper.sweep`, `taskwipe.hubstate`): at most every 10 minutes, for up to 20 tasks it still holds
  rows of (`wipe.HELD`: sessions, checkpoints and logs, and the kept chat and task whiteboard - `read_event` - and
  title and agent name - `profile_event` kinds `task.meta`, `task.agent_name` - of a task that never ran on the
  device; its auto-merge attempts, `runner.auto_merge_attempt`, also of a link the watch cannot open of a task the
  device holds nothing else of, ADR-695 section 10; and every task it holds a key of, `TaskKeys.tasks`, whose event
  copies are sealed with it), none listed and none recorded, in turn by task ID, it reads the existing `GET /v1/device/tasks/{task}`.
  An
  open task is asked again only after every other such task was, so the requests stay at 20 per 10 minutes however
  many tasks the device received events of.
  `closed` records the task; `404` (`gone`: the device was unassigned from
  the task's workgroup, or the task does not exist) records it as well, as `gone` (`runner.task_wipe.learned`, see §3)
  - what the device may no longer read it no longer keeps; `open` and an unreachable hub change nothing.
    This covers a
    task whose sessions all ended before its close, a task that never ran on the device but whose chat, whiteboard or
    title reached it through the inbox, a device unassigned from the workgroup and every task closed before this change.
    No hub change is needed.
- The wipe of a recorded task waits while the desired state still lists one of its sessions, and while a precondition
  holds (`taskwipe.wipe.GATES`): a session that has not ended; a live work, browser or test VM, a live workgroup VM made
  for it (ADR-112) or a dedicated Mac that is not released, or not followed by an erase its source confirmed (the rule
  of `mac.records.erased_since_use`, `mac_erase.confirmed_at`; a failed erase holds the wipe); a running operation; a due or not uploaded
  checkpoint; a hub that does not hold the task's newest checkpoint (`upload`: a checkpoint or log the hub refused -
  a quota, a hub without the route - is the only copy and holds the wipe; an older refused checkpoint goes once the
  hub holds a newer one); usage not yet written to the outbox; an outbox item of the task (`outbox`, by its
  `task_tag`: one the hub has not acknowledged, one held for a newer key epoch, and one the hub acknowledged until the
  retention prunes it, at most an hour later - a restored hub may ask for it again, and only the task's key opens it);
  a pull-request link or involvement not registered at the hub; an auto-merge attempt not reported (`auto_merge`,
  ADR-695 section 10; not for a task recorded `gone`, whose attempts the hub never ends); a session a guest still holds (`guest`, §2).
  Each of them is ended by its existing path; the wipe only
  waits.
  The preconditions are checked again inside the deleting transaction, so a session that started meanwhile
  keeps everything.

### 2. What goes

In this order, so a failure leaves the IDs the next attempt needs (`taskwipe/wipe.py`):

1. The task's IDs: the task, its sessions, operations, checkpoints and logs, events (prompts, read events, operation
   results, platform prompts) and the workgroup VM each session ran on.
2. The sessions in the guests: the new guest control action `purge` (`POST /v1/sessions/{id}/control`,
   `control_routes/purge.py`, `SessionManager.purge`) removes an ended session's directories (workspace with its
   checkouts, transcript, downloads, temporary files), harness file, meta file and user at once - the removal of the
   ADR-539 cleanup without its grace time - and then its rows in the guest's journal database (`journal`, `pending`,
   `prompt_registry`, `ping`, `session`) and the draft pull-request state of its task (`guest_meta`
   `draft_pr:<task>`; the runner names the task in the request, `task_id`, because the ADR-539 cleanup may have
   removed the meta file that names it).
   The request keeps the control call's short timeout, because it runs in the
   serialized reconcile run; a guest that does not answer in time (it may still be removing a large workspace) counts
   as not purged yet and is asked again by the next attempt.
   Records the runner has not acknowledged yet must still reach it: while one is left the guest
   removes nothing and answers `503 unavailable` (`detail.cause` `journal_unacked`; `user_left` when the user could
   not be removed; `key_left` while the kernel keeps a session folder's key, section 4).
   A purged session is unknown to the guest (`404`, counted purged).
   A deleted VM took its sessions
   with its disk.
   A session on a stopped VM, on a guest before this change (`taskwipe.guest.PURGE`, change file
   `contract_changes/ADR-776.json`), whose guest answered `503` or whose guest did not answer within the control
   timeout is `guest_left`: the attempt stops here and the
   wipe stays open, waiting (`guest`), until each such session is purged or its VM deleted; held beyond the hold
   (§3) it is a loud failure `held_guest`, retried like any other.
3. Files below the runner home: every entry directly below `<home>/tmp/` (the per-operation scratch `op-<operation>`)
   and `<home>/contexts/` (the checkpoint cache `<object>`) whose name holds one of the IDs, counted before and checked
   gone after; never through a symbolic link.
   Then the blobs only this task used: each blob of the encrypted blob store (`<contexts>/blobs`) that
   `runner.context_blob_use` (migration `0081_task_wipe`) names for this task and for no other task of the device.
   Until 2026-12-26 the kept GitHub archives (`<home>/github-archives`) went the same way; since then no archive is
   kept (ADR-370, note of that day), nothing writes `runner.github_archive_use`, and its old rows go in step 4.
   Until the ADR-072 addendum of 2026-12-12 a
   checkpoint recorded every blob of its bases before its reduction; since then no checkpoint records, writes or locks
   a blob, and only the restore of a checkpoint sealed before (`git.json` v1) reads the store.
   The blobs go under the
   store's exclusive lock, taken before the usage is read: a restore holding the shared lock holds the attempt
   (`blobs`).
   The usage rows go in step 4.
   In the bulk-file pool, never on the event loop.
4. In one transaction: every row of every table of the schema `runner` (but `task_wipe`, `schema_version` and
   `outbox_held`) one of whose owner columns holds one of the IDs (`wipe.OWNER_COLUMNS`: the row's own `id`, and
   `task_id`, `dedicated_task_id`, `session_id`, `session_key`, `operation_id`, `object_id`, `event_id`,
   `prompt_id` - the task, session, operation, checkpoint or event the row belongs to).
   Of a row of `subagent_instruction` the subagent's session (`child_session_id`) is an owner as well (`wipe.TABLE_OWNERS`, ADR-088 amendment PR-5819): on the device of a subagent whose parent runs elsewhere nothing else says that the row and its sealed result text are the task's.
   Any other column that only refers to
   another object - a notice's `ref`, the checkpoint a session was restored from, a duplicate's original, a parent or
   child session, an author - is never matched: the row of an open task that names the closed task (a pending notice
   about it, a successor restored from its checkpoint) is the open task's and stays.
   The table list is read from
   the catalog, so a table added later is covered without a change of the wipe, and a test fails until the new table
   is named as covered (and deleted by an owner column) or as holding no task's data; tables that reference others go
   first, so the count includes the rows of cascades.
   The task's kept read events (prompts, outputs, its task
   whiteboard; `read_event`) and its `task.meta` and `task.agent_name` (`profile_event`) go too, yet other sessions -
   and the task's own once it is reopened - still read them (`get_task_messages`, `get_whiteboard` level `task`, the
   titles of `list_tasks`, `get_task` and `get_context` and of the harness context of a session start, the agent
   name of `get_context`; a title or agent name only while the device keeps no such event of the task since,
   `sessions.profiles.kept`, so a newer one - also a reset to the automatic name - never brings back an older one).
   So before they go, each
   workgroup scope they lay in is marked (`runner.read_refetch`, migration `0082_read_refetch`): the scope, a SHA-256
   of a fixed prefix and the task ID (never the ID) and the range of scope sequence numbers up to the scope's inbox
   cursor.
   A read of a marked task asks the hub for that range again (`queries.refetch`: the existing `GET
   /v1/device/pull` with a cursor and the read's `kinds`, which the hub never records as a drain), keeps only the
   task's events, verifies each like the inbox (header, `lh` within the verified log, author and right at `lh`) and
   keeps them only in memory for that answer; what came after the mark reaches the device by the inbox as before.
   A
   hub that cannot be reached refuses such a read `unavailable` instead of answering with a chat that lacks its
   history, and so does a range the hub still has more of after 1000 pages (logged `runner.queries refetch_cut`).
   The
   task's `prompt_withdrawal` rows go as well, so a SHA-256 of a fixed prefix and each withdrawn prompt's event ID is
   kept with the mark (`runner.read_refetch_withdrawn`, same migration; never the ID), and the refetched chat leaves
   those prompts out as the kept one did.
   A task that was never wiped has no mark and costs no request.
   An ended erase record of the task's Mac keeps its box and loses its link to the Mac.
   Before
   the rows go, what the workgroup's merge gate reads of the task is kept as references with session tags
   (`runner.merge_gate_fact`, `reviews.gate_facts.keep`, §4).
   Then the
   record of `task_wipe` and the outbox item `audit` `runner.task_wiped` with result `ok`.

### 2a. Operation results are sealed with a key of their task

PostgreSQL does not remove a deleted row: it stays as a dead row version in the data files until the space is reused,
in the WAL until the segment is overwritten, and in any copy of the store (the clone an update keeps,
`install.update`).
`VACUUM FULL` rewrites a table into new files, but the old files' blocks, the WAL and a clone keep
the bytes.
So the plaintext of an operation's result - the log lines of a `loki.query`, the rows of a `dfx.debug`,
the mails of a `mail.find`, a test run's output - never reaches the store (crypto-shredding):

- Each task gets its own key on the first seal: 32 random bytes in `<home>/keys/tasks/<task>.key` (mode 0600, outside
  the store, so no row, WAL record or clone of the store holds it; `agent_runner.taskkeys`).
- `runner.operation` keeps the whole result and the whole answer to the session only as `result_ct` / `answer_ct`
  (store migration `0083_sealed_results`): AES-256-GCM under the task's key with the row named in the AAD
  (`crypto.storage` purpose `task`, context `operation:<id>:<column>`).
  The plain column `result` keeps only the
  reference keys other rows are found by (`operations.records.REFERENCES`: pull request numbers, commit SHAs, branch
  and repository names, run IDs, the A38 check's `{run, head}`; `{}` for every other type), `answer` only
  `{operation_id, status}`.
  Reading a row opens both again.
- The device keeps a task's events in three more places, each under keys it holds for good (the storage key, the
  workgroup's epoch keys): the outbox (every event draft until the hub acknowledged it - among them
  `operation.result` and the session's `session.tool` and `session.output` with what an operation answered - and the
  push's sealed event), the verified `operation.result` events (`runner.operation_result`) and the kept chat
  (`runner.read_event`).
  Each is sealed with the task's key as well (`taskseal`): a draft keeps its header in the
  clear and its body only under the task's key, a sealed event only its header next to the whole event sealed with
  the task's key - so the workgroup's key alone opens no local copy.
  The readers (the push, the scope queues, the
  local drafts of `event_drafts`, `operations.stored.open_stored`, `projection.open_body`) open them with the
  task's key first.
  An outbox item of a task carries `task_tag` (a digest, never the ID); the wipe waits while one is
  left in the outbox, acknowledged or not, or held (gate `outbox`): an acknowledged item stays until the retention
  prunes it, and a restored hub may ask for it again (`rewind`) - only the task's key opens it for that push.
  The key
  is in memory once read (`TaskKeys.warm` at the daemon's start); the session start, the pipeline and the inbox read
  or make it before their transactions.
  The inbox keeps a task's event under the task's advisory lock
  (`taskseal.lock`), which the wipe holds from its mark to its commit: an event is kept before the mark (then marked,
  deleted and asked from the hub again) or after the commit (then sealed with a new key), never sealed with the
  destroyed key above the mark.
  The sweep also asks the hub about every task the device holds a key of (an event of a
  task that never ran here).
- `runner.test_run.result` keeps the run's outcome without its output (`tail`, the last lines it printed; `summary`
  holds counts and `log` the log reference `{bytes, kept}`, the sealed log object of a run that ended before the ADR-080 addendum of 2026-12-12): the output is the operation's result.
- Step 4 destroys the task's key inside the deleting transaction, before the commit: the key is forgotten, the file's
  name removed and its directory synced, then the removed file's bytes are overwritten with zeros through the open
  descriptor and synced - under the lock a reader of a key file takes, so no reader caches a half-destroyed key, and
  a file of zeros is never taken for a key.
  From then on every copy of the ciphertext - live row, dead row
  version, WAL record, clone - is unreadable; a store restored from before the wipe reads those rows with their
  reference keys only.
  A failed commit leaves rows no key opens, which the next attempt deletes - or, when the task
  is listed open again before, `note` (§4).

Tested on a real cluster (`test_no_plaintext_of_a_result_outlives_the_wipe_in_the_database_or_wal`): every file of the
database and every WAL segment, read after a checkpoint, holds the query text of the parameters (the scan finds what a
row holds, also after the wipe), never the log line of the result; after the wipe the ciphertext is still there and
no key opens it.

### 2b. The files the runner writes of a task are sealed with its key

Removing a file does not remove its bytes: they stay in the disk's free space until the blocks are reused, and on a
copy-on-write file system (APFS) or an SSD that spreads its writes an overwrite before the removal may land in other
blocks.
Overwriting is therefore no guarantee.
Every file the runner itself writes that can hold a result, an answer, a
transcript or a workspace of a task is written sealed with a key the task's key wraps, so the destruction of the task
key in step 4 makes every copy of it - the removed file, its blocks in free space, a backup of the disk - unreadable:

- **`<home>/tmp`, the scratch of a task** (`agent_runner.sealfile`): a directory made for a task (`bulkio.scratch_dir`,
  `bulkio.make_scratch`, `github.snapshot.fresh` / `ensure`) is bound to the task; every file below it is written as a
  sealed file: a random file key of that file alone, wrapped with the task key (`seal_local`, purpose `task`, context
  `file:<task>`), and the content in segments of 1 MiB, each AES-256-GCM under the file key with its index as nonce and
  a flag on the last one (a cut file does not open).
  The readers seek by segment, so the checked archives read their
  members at offsets as before.
  Covered so: the checkpoint's export and reduced archive and the restore's downloaded
  and expanded archive (`contexts.checkpoint`, `contexts.restore`, `ctx-*`; the archive walks in the worker processes
  get the seal with their arguments, `contexts.offload`); the exports, packs, merges and push archives of a work VM or
  Mac mirror and of `fetch_file` (`workvm.manager`, `mac.manager`, `workvm.sync`); a test run's workspace export and
  its output mirror (`workvm.testrun`: the output is kept in memory and written only as sealed pieces); until the
  ADR-631 addendum of 2026-12-12 also the copy of the workspace of a test run handed to another device (`handover`,
  removed since); the browser's
  upload archive (`workvm.browser`); the Cloudflare Pages pack (`cfpages`); the blobs, workspace digest, bundle and
  import archives of `github.checkout`, `github.bundle`, `github.commit`, `github.merge_base`, the branch keeper and the
  pull-request watch (`op-<id>`, `op-keeper-*`, `op-watch-*`).
  Since #3335 also the inputs and kept answers of the calls of a work VM the hub placed on this device (`workvm.remote`, `workvm.placed_target`); once the wipe dropped the binding, such a call is refused, never written in plaintext.
  What a host tool reads is streamed from the runner's own
  process (`limactl shell` gets its stdin from the runner, the guest gets imports as a stream), so no plaintext copy is
  written for a tool.
  Directories of no task stay plain: the image builds, the login relay (`login-<id>`, a sign-in of
  the owner, not task data), the archives of `github.checkout` and `github.merge_base` in `op-<id>/repository/`
  (repository content as GitHub serves it, gone with the operation; until 2026-12-26 links of archives kept for every
  task that reads the same commit; §4); the payload of a CI check handed to or from
  another device (`handover-<id>.tar`) is no longer written since the ADR-631 addendum of 2026-12-12.
- **`<home>/contexts`, the checkpoint cache** (`contexts.cache`): each chunk, already sealed with the workgroup's epoch
  key (ADR-072), is stored sealed once more with the task key (context `context_chunk:<object>:<index>`, marked by a
  prefix).
  Once the key is gone a cached chunk reads as missing.
  A chunk cached before this change has no prefix and is
  read as it is, so an upload pending across the update completes; it goes with its object.
- **Session, export and checkpoint archives** are the files above; the operation results and outbox copies are rows
  (§2a).

The seal of a directory lives in the daemon's memory only, and the daemon empties `<home>/tmp` at its start, so no
scratch file outlives the binding that opens it.
The wipe drops the binding of every directory it removes and, with
the destruction of the key in step 4, every binding to the task's seal (`sealfile.forget`), so no copy of the key
stays in the daemon's memory either.
Tested in the proof of §2a and in `test_sealfile.py`: a result line written as a scratch file of the task and as a cached chunk is in
neither file in plaintext and reads back whole while the task's key exists; a byte copy of the scratch file kept after
its directory went, and the cached chunk left in place, open with no key after the wipe.

### 3. Report and failure

- The audit `runner.task_wiped` (target `task:<task>`) carries counts and a closed code only:
  `{rows, entries, bytes, guest, guest_left, attempts, reason}` (`guest_left` is 0 in an `ok` audit: the wipe waits
  for those sessions) - never a path, a name or content
  (`contracts/audit/runner.task_wiped.json`).
  It names the task as its `task_id` for a task learned `closed`.
  For a
  task learned `gone` it carries no `task_id`: the hub refuses an audit item naming a task the device may not read
  (`agent_hub.outbox.handlers_audit._scope`: `not_found`, `forbidden`), so the item names the task only as its target
  and the hub stores it as a row of the device.
  `runner.task_wipe.learned` keeps how the task was learned; the device
  may leave the task's workgroup while the wipe waits, so a task learned `closed` that the desired state no longer
  names is asked about once more where an attempt writes an audit or the gate `auto_merge` holds it (before its
  deleting transaction, before a failure with a new reason, and before every failure `held_auto_merge`, also with the
  same reason: only the answer `gone` lets that gate through, then the next attempt wipes) and recorded `gone` on that
  answer.
  A waiting attempt asks nothing: these questions follow the retry back-off, at most one per attempt, next to
  the sweep's `SWEEP_BATCH` per `SWEEP_S`.
- An attempt that fails - any exception, a file that cannot be removed or is still there, a guest that refuses the
  purge (a guest that does not answer in time is `guest_left`, §2) - records `failed` with a closed code (the runner error code, the error number's name, `files_left`,
  `error`), and is retried after `30 s * 2^(attempts-1)`, at most hourly, until it succeeds.
  A precondition that still
  holds a day after the close counts as a failure `held_<precondition>` and is retried the same way.
- Each failed attempt is loud: the log line `runner.alert task_wipe_failed task_id=… attempts=… reason=…`, the device
  counter `agent_runner_device_task_wipe_failures_total` with the Grafana rule `agent-runner-task-wipe-failed`
  (critical; any failure within two hours, so it stays while the hourly retries fail) and, for the first failure and
  every new reason, the audit `runner.task_wiped` with result `failed`, visible at the hub.

### 4. What stays

- The encrypted history on the hub: events, checkpoints, logs.
  A reopened task restores from the hub's newest
  checkpoint as on any other device (ADR-072), and its chat, whiteboard, title and agent name are read from the hub
  again (§2 step 4).
- The marks of the wiped task's scopes (`read_refetch`): a scope ID, a digest of the task ID and two sequence numbers -
  no ID of the task and no content; and the digests of its withdrawn prompts' event IDs (`read_refetch_withdrawn`).
- Outbox items of other tasks and of none (the retention task deletes each an hour after the hub acknowledged it).
  The wipe waits until no item of the task is left in `outbox` or `outbox_held` (gate `outbox`), so it may wait up to
  an hour after the hub acknowledged the task's last item; what PostgreSQL keeps of a pruned item of the task is
  sealed with the destroyed key.
  The outbox is the device's channel to the hub.
- The blobs of the blob store (`contexts.gitpart`) another task of the device also used (§2 step 3), with that task's
  usage rows.
  The git trees
  (`contexts.gittree`) are rows of the task's sessions and go in step 4.
- Deleted rows in the runner's PostgreSQL: the storage engine keeps them as dead row versions in its data files and
  WAL until the space is reused (normal autovacuum).
  Of an operation's result and answer they hold only the
  ciphertext under the destroyed task key and the reference keys of its type (§2a), and of the task's outbox items,
  `operation_result` and `read_event` copies only their headers and the ciphertext under that key - no key the
  device still holds opens them.
  What else they hold is the operation's parameters (the session's request, for
  example a query text) and IDs, codes and times, and the copies of the task's prompts (`prompt_event`) and title
  and agent name (`profile_event`) under the workgroup's epoch keys.
  Of the merges of the task's pull requests they
  hold, in plaintext, what the runner keeps to check a merge commit: the prepared merge of a `github.merge_base`
  (`merge_prep`: the changed paths with their blob SHAs, the conflicts - paths and kinds, the list its result names as
  `conflicts` - the blob SHAs of both sides and the lines that look like conflict markers in the file versions of
  both sides) and the paths the branch keeper's merge found in conflict (`branch_keeper.conflicts`): paths, SHAs and
  lines of the repository's files as GitHub serves them, never a session's transcript or another operation's result
  or answer.
  The guest journal (SQLite) zeroes them as well (`secure_delete`, the WAL emptied after a purge), and
  holds a session's content only sealed under a key of its task (the bullet of the guest session folders below).
- The 32 bytes of a destroyed task key on a copy-on-write file system (APFS): the overwrite may go to new blocks, so
  the old bytes can remain in the disk's free space until reused - random bytes, not the results.
  The disk's own
  encryption (FileVault) covers them.
- Rows written before store migration `0083_sealed_results`: a result written in plaintext before the update stays
  plaintext until its task's wipe, and then a dead row version like any other.
- The blocks of removed files the runner wrote of the task (§2b): ciphertext under file keys only the destroyed task
  key unwraps.
  The blob store's blobs (`contexts.gitpart`, sealed with a key of the device) are repository content as GitHub serves
  it, kept for every task that reads the same commit, never a result; so were the GitHub archives kept until
  2026-12-26, which the first start of a runner without them removes; a scratch file of an operation of no task (a login) is not task data.
- What the merge gate of the workgroup reads of the task (`runner.merge_gate_fact`, store migration
  `0084_merge_gate_facts`, `agent_runner.reviews.gate_facts`): `github.merge` with merge criteria compares the verdicts
  and commits of every task of the workgroup (ADR-094 section 5), so the wipe keeps, in its deleting transaction, per
  succeeded `review.verdict` the repository, the number, the head, the outcome and the profile and per commit the SHA,
  each with the session as a tag (SHA-256 of a fixed prefix and the session ID) - references, no content, no ID of the
  task.
  A rejection by a reviewing task that has closed still blocks its head, and a session that wrote the pull
  request is still kept apart from its verdicts.
  Only `github.merge` reads them; `github.list_reviews`, whose verdicts
  name their operations, lists only the verdicts of operations the device still holds and those of the session's task
  on other devices from their kept result events (the ADR-1417 addendum of 2026-12-21), never the kept facts of a
  wiped task.
- **The guest session folders and the per-task VM disks** (#883).
  Inside the shared workgroup VM the guest keeps a
  session's directory (transcript, workspace, the staged context of a restore, the deferred initial prompt) in an
  fscrypt v2 directory (`agent_guest.fscrypt`: contents AES-256-XTS, names AES-256-CTS) under a key of the session that
  the runner derives from the task key (`taskwipe.folders.session_key`) and sends with every start and resume (`fs_key`)
  and with the stage of a restored context and the export of a checkpoint (header `X-Folder-Key`); the kernel holds it
  in memory only, the purge removes it and so does the removal of a staging unless the session's own folder still
  uses the key (then the session's purge removes it), and a restart of the VM leaves the folder
  ciphertext until the next resume - or, for a session that ended with the restart, its checkpoint's export - brings
  the key again.
  A file export serves only a live session, whose start or resume brought the key.
  A session writes
  nowhere else on the disk (its `/tmp` is a tmpfs, its only writable path its folder).
  A work, browser or test VM opens
  its task volume before the task writes anything and again after every start (`WorkVms.open_volume`, `volume_ready`,
  `workvm-job crypt`): a preallocated plain dm-crypt device (aes-xts-plain64, no header, no key material on any disk)
  whose key is the key of the VM derived from the task key (`taskwipe.folders.volume_key`), passed as a key file on
  stdin and held only in the kernel; the workspace, `/tmp`, `/var/tmp`, `/root`, `/home`, the container runtime's
  directories and the platform helpers' files of the task (`/var/lib/workvm`: the jobs with their output and the
  screenshots of `workvm-browse`; `/var/lib/workvm-browser`: the platform browser's profile, uploads, downloads and
  screenshots) lie on it.
  So the destroyed task key ends both: the blocks of a purged folder in the VM disk's free
  space and of a deleted VM's disk in the host's free space are ciphertext no key opens.
  The guest journal of the VM
  (one SQLite file of every session, outside the folders) holds what a session's records carry - output, tool calls,
  hook events, requests, the answers of its operations - so its content is sealed too (`agent_guest.journalseal`): the
  body of every record of a kind with content of a session with a folder key (all but the kinds of codes, times, IDs
  and counts, `journalseal.CLEAR_KINDS`: states, errors, usage), `pending.request`, `pending.answer` and the sender line
  `prompt_registry.speaker` under the session's journal key, HKDF-SHA256 of its folder key, and the prompt digest
  `prompt_registry.sha256` keyed with it.
  The guest keeps that key in the session's encrypted base (`journal.key`,
  root's, 0400): readable while the kernel holds the folder key, across restarts of the control process, gone with
  the purge.
  The cipher uses the standard library only, as every guest module but the boot key's of ADR-538 step P3 (the kernel's AEAD socket `algif_aead`
  is disabled in the Ubuntu image): a SHAKE256 keystream under the key and a random nonce, the construction of KMAC
  (NIST SP 800-185), with HMAC-SHA256 over the session, the record's kind or column, the nonce and the ciphertext,
  checked before anything is decrypted.
  The runner opens a sealed record with the key it derives from the task's key
  (`agent_runner.sessions.sealed`, before the record's handler; one that does not open is skipped like an invalid
  record), the guest only where it reads such a record back itself (its counters, its transcript reader:
  `Journal.body`).
  A session whose folder is encrypted but locked (a VM restarted before the session's resume, or one
  whose folder the guest locked for its purge or removal) has no content - its agent cannot read its folder - so a
  record with content is refused (`folder_locked`), and so are a pending call, a late answer and a prompt registration
  of it (`not_found`): nothing of it is written in clear.
  That a session has a journal key is also kept outside its
  folder, as an empty mark `<session>.sealed` in the guest's meta directory written before the key file and removed
  only by the session's purge with its rows, so a session the cleanup removed after it ended stays locked, also when
  its folder was never unlocked after a restart of the VM and after a restart of the control process.
  So the rows the purge zeroes, the pages SQLite freed before, the WAL frames before a
  checkpoint and their blocks in the VM disk's free space hold of a session's content only ciphertext the destroyed
  task key opened.
  What stays outside: the guest's metadata of a session (IDs, digests, the fact lines of its harness,
  a pending notice) in its meta directory, and of its journal rows the sequence numbers, times, kinds, session and
  prompt IDs, the records of `CLEAR_KINDS`, the state of a pending call, the draft pull-request state of its task
  (repository names, pull request numbers) and the records written before this change or for a session without a
  folder key, which the purge zeroes
  (§2 step 2); and on a work VM what the task installs or writes outside
  those directories (`/usr`, `/etc`, `/opt`, package caches, other services' data under `/var/lib`).
  A guest of an older
  golden gets no key and keeps its folders as before (its guest version names it); a VM of an older work image keeps
  its files as before and is logged once (`volume_unsupported`); the new golden (ext4 `encrypt` feature) and work image
  (`cryptsetup`, helper version 4) roll out only with the owner's approval.
  Until #776 and #883 are live on every runner,
  production-log access (`loki.query`, ADR-775) stays off for every workgroup.
- On the device of a child whose parent runs on another device (ADR-631): the kept instruction of the parent
  (`child_params`), named by the parent's session and operation, which this device does not hold, until its retention
  removes it a day later (`subagents.remote.KEEP_PARAMS`).
  Like the kept outputs of a remote child
  (`remote_child_event`, which the wipe deletes), it is kept with only its header in the clear and the event sealed
  with the task's key (`taskseal.wrap_event`), so it opens no more after the wipe.
- A reopened task whose wipe attempt destroyed its key and then failed to commit (step 4): its rows came back while
  the key did not.
  When the desired state lists the task open again, the copies that key no longer opens go
  (`wipe.drop_unreadable`, under the task's lock): its kept read events as a wipe deletes them, marked first so a read
  asks the hub for them again, and every kept event of the task that does not open.
- The daemon log: IDs and codes, never content (its own rotation bounds it).
- Nothing in the guests: a session a guest still holds keeps the wipe open (§2) until it is purged or its VM deleted.
- Nothing the hub does not hold: a checkpoint or log the hub refused holds the wipe (§1) instead of being deleted.
- Rows of shared scope (organizations, workgroups, persons, VMs and boxes of the device) are not the task's, and
  neither are the rows of open tasks that refer to the closed one (§2 step 4).

## Consequences

- A hub before this change refuses the outbox item (`rejected`, HOT-44); the runner logs it and raises `runner.alert
  outbox_item_rejected`.
  Roll out the hub first.
- The purge reaches a workgroup VM only with its next golden; until then the wipe of a task with a session on such a
  VM (or on a VM that stays stopped) waits and, a day after the close, fails loudly (`held_guest`) every hour until
  the VM runs the new golden or is deleted.
  A checkpoint the hub refused for good holds its task's wipe the same way
  (`held_upload`), alerted every hour, until an operator decides about the copy or the task is reopened and a newer
  checkpoint reaches the hub; the device never decides to drop the only copy.
- A reopened task on the same device restores its conversation from the hub; the device keeps no local copy of the
  newest checkpoint for it any more (the cache of ADR-072 §4 kept the newest checkpoint of every task; amended there).
- A read of a wiped task costs pull requests of its marked range (at most 1000 pages of 200 events of the read's
  kinds; a longer range refuses the read `unavailable` rather than answering with a part of it); reads of other tasks
  cost nothing more.
- Not chosen: a list of tables in the wipe (it would miss every table added later); deleting the outbox items of the
  task (they are what the hub has not acknowledged yet); wiping while a session still runs (it would lose its work).
