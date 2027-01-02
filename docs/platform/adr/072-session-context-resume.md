# ADR-072: The original session continues - encrypted context checkpoints and restore on any VM

Status: Accepted (2026-11-23)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §8: a runner device of the platform loses the workgroup key with P7, so who computes the pull-request tag, seals the link body and registers the link from then on is part of open decision D-538-3 (recommendation: the central executor); until then the runner does it as decided here.
Amended by the addendum of 2026-12-12 below (rule E-67, owner decision): a checkpoint holds no workspace - the hub stores no copies of code; the restored session checks its repositories out from git (§§2, 7).
Amended by [ADR-776](776-a-closed-task-leaves-nothing-on-the-runner.md) (2026-12-07, rule E-62): §4: the local cache keeps the newest checkpoint of a task only while the task is open.
Once the task is closed and the hub holds its newest checkpoint, the runner removes the task's cached checkpoints and logs with the rest of the task; a restore of a reopened task downloads from the hub like on any other device.
A checkpoint the hub refused (quota, a hub without the route) stays the only copy: it holds the wipe, which fails loudly (`held_upload`) a day after the close and is retried, and is never deleted silently.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): §4 and §6: the checkpoint interval, the size limits and the restore wait are the hub's `context` (`interval_s`, `workspace_mib`, `transcript_mib`, `wait_s`); the size cap of the local cache stays a bound of the device - the device state's `decisions`, which the hub stores per device;
the device holds no default of its own.
Amended by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): §§1, 4 and 6: every agent gets a final archive at the hub, a subagent included, and the archive is kept per conversation and no longer one per task.
The fast path of an idle or suspended session on its own VM falls away, because no agent rests.
§§1, 4 and 6 mark the three sentences this replaces, and they describe the built state until steps 4, 5 and 8 of ADR-5806 are merged.
Step 4 is built with pull request #5835 (amendment of 2027-01-02 below): a subagent that ends gets a final archive at the hub, kept per conversation.
For main sessions §§1, 4 and 6 still describe the built state.
The first part of step 5 is built with pull request #5841 (amendment of 2027-01-02 below): a conversation restored from its archive keeps the paths of its work directory (§7).
Points 2 and 3 of that amendment name the exceptions: the archived session's own directory, a sandbox that already exists, and a `cwd` of another form.
Amended by [ADR-5898](5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) (2027-01-02, rule [E-112](../KONZEPT.md#e-112)) for the target design: the local files of a session are synchronized to the central store, so what git does not hold is no longer lost with the VM, and a restored session gets its local files back.
The addendum of 2026-12-12 ("a checkpoint holds no workspace") describes the built state until steps 8, 9 and 10 of ADR-5898 are merged.

- [KONZEPT](../KONZEPT.md): [Idee 39](../KONZEPT.md#k-idee-39), [Idee 40](../KONZEPT.md#k-idee-40), [Idee 43](../KONZEPT.md#k-idee-43), [Idee 44](../KONZEPT.md#k-idee-44), [§16](../KONZEPT.md#k-16)
- Deviates from DESIGN.md: no
- Summary: The original session continues: encrypted context checkpoints of the transcript at the hub (until the addendum of 2026-12-12 also of the workspace;
  since then no workspace - the code comes back from git) (zero-knowledge, chunked, quotas), restore with `claude --resume` of the same conversation on any VM or device (on another device from the final checkpoint only when it is within the limit: a final checkpoint above `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by default since the ADR-111 addendum of 2026-12-08, stays on the old device;
  the session then continues from the newest checkpoint the hub holds, an earlier one, so the work after it is lost, or, without one, by the reported emergency path), the fresh session only as a reported emergency path, PR → task as an opaque tag

## Context
- [Idea 40](../KONZEPT.md#k-idee-40): on a later change request the platform finds the earlier task/session and restores
  **the original Claude Code session with its complete context**, also on another suitable Lima VM; "it is not enough
  to start a new session with a summary".
  [Idea 43](../KONZEPT.md#k-idee-43) (sentence 4): continuing a task uses the original
  session and its context.
  [Idea 39](../KONZEPT.md#k-idee-39): after the task is closed, logs, results **and context** are
  kept. [§16 point 3](../KONZEPT.md#k-16-b3): "the session is resumable after completion"; [§16 point 7](../KONZEPT.md#k-16-b7): still to
  be checked "session restore across devices".
  [Idea 44](../KONZEPT.md#k-idee-44) (basis only): sessions are synchronised
  continuously so that they continue on another device without losing the last synchronised context.
  The concept
  lives in the agent repository ([KONZEPT.md](../KONZEPT.md)); the links are absolute so that they resolve from both
  repositories.
- Before this ADR the platform continued the original Claude Code session only while the main session was `idle` or
  `suspended` on **the same VM** (`claude --resume`, `agent_runner.prompts.resume`, ADR-025).
  After `stopped`/`failed`,
  "Close task", a VM change or deletion, or more than seven days (guest retention), the hub created a new main session
  that started **fresh** and was told to read the chat (`RESTART_LINE`, decisions RUN-05 no. 20, 03-api.md §4.6.3) -
  exactly the path idea 40 excludes.
  The audit AUD-04 (N1, W9) ranks this the most important gap.
- Spike `spikes/session-resume` (workspace, KOR-33): see "Evidence" below.
- Constraints: the hub is zero-knowledge (00-overview.md §3); transcripts and workspaces contain secrets; the VM is
  untrusted for the host (B4); the session is untrusted for the guest (B5); forward and backward compatibility with
  runners and hubs in production (PROJECT.md decision 10).

## Decision

### 1. What "the session" is
The concept's session is the **Claude Code conversation** (`claude_session_id`, its transcript) together with the
**workspace** it worked on.
The hub keeps its model of platform sessions: every run of a task's main agent is a row
of `hub.session`; `stopped`/`failed` stay final.
A follow-up after `stopping`/`stopped`/`failed` or on a closed task
still creates a new main session row (03-api.md §4.6.3), but that row **continues the same conversation**: the runner
restores the newest context checkpoint of the task into the new sandbox and starts `claude --resume
<claude_session_id>` with the **same** `claude_session_id`.
The transcript keeps every earlier turn; nothing is
summarised.
The `idle`/`suspended` fast path on the same VM is unchanged.
(Amended 2027-01-02 by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md), rule [E-109](../KONZEPT.md#e-109):) this sentence is replaced for the target design: no agent rests on its VM, so there is no fast path, and every follow-up starts a successor from the archive at the hub.

### 2. Checkpoint content (context archive v1)
A checkpoint is a tar archive produced by the guest (`POST /v1/sessions/{id}/context/export`), members in this order:
1. `context.json`: `{"v":1,"agent_kind","agent_version","claude_session_id","session_id","task_id","cwd",
   "created_at","transcript_files","workspace":"included"|"omitted_too_large"|"empty","workspace_files",
   "workspace_bytes"}` (`cwd` = the session's work directory at export time).
2. `transcript/<path>`: only the conversation's own files below the session's Claude configuration directory
   (`home/.claude/`): `projects/<cwd slug>/<claude_session_id>.jsonl` and the companion directory
   `projects/<cwd slug>/<claude_session_id>/**` when present and `todos/<claude_session_id>-*.json` (spike: only the
   JSONL is required; the companion directory holds large tool results whose stored paths must stay valid; anything
   else - `settings*.json`, `.claude.json`, `commands/`, `agents/`, `skills/`, hooks, credentials - is **never**
   exported, so a session cannot plant configuration into its successor).
   `file-history/<claude_session_id>/**` is
   not exported since the addendum of 2026-12-08 below; a stage still accepts it from an older archive.
   Since the
   addendum of 2026-12-12 "a checkpoint holds no picture" below the conversation files hold no picture.
3. (Until the addendum of 2026-12-12; since then a checkpoint holds no workspace - the hub stores no copies of code -
   and carries `git.json`, the reference of the repositories, instead.)
   `work/<path>`: the workspace (`/srv/sessions/<id>/work`): regular files with their execute bit (modes reduced to
   `0644`/`0755`), directories including empty ones, and symbolic links that stay inside the workspace (as links);
   devices, FIFOs, links leaving the workspace and protected names are left out, and every omission is counted in
   `context.json` (review amendment 5).
   When the workspace exceeds the workspace limit (§6) it is left out
   (`"workspace":"omitted_too_large"`) and the transcript is still saved; the restored session and the user are told
   so (`context_reason` `workspace_omitted`, or `workspace_partial` when entries were left out).
   A JSONL line that is incomplete at export time (the agent was writing) is cut off at the last line feed; apart from
   the pictures (addendum 2026-12-12) the export does not change or refuse transcript lines otherwise (AEAD, digest and manifest secure the integrity; Claude Code tolerates its
   own damaged lines, review amendment 13).
   The export first waits, bounded, until the conversation file is quiet - for
   an `idle` session until the turn's final answer is written, because the `Stop` hook reports `idle` before Claude
   Code writes the turn (KOR-33 E2E) - and a conversation without a complete turn (no `user` and `assistant` record)
   is never a checkpoint: the guest answers `state_conflict` and the runner refuses such an archive
   (`context_incomplete`; at a restore `context_invalid`, the reported emergency path).
   The archive is read on the host with the untrusted-archive rules of `agent_runner.github.tarsafe` (regular files and
   directories only, normalised relative paths, sizes and counts checked) before it is encrypted.

### 3. Encryption (zero-knowledge, keys of the task's workgroup)
- The archive is compressed (gzip, level 6) and split into chunks of at most **2 MiB** of compressed bytes.
  Since #2766 the runner makes them of 256 KiB, so that the hub receives and stores each within 100 ms ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)); the limit stays, and the sizes may be mixed.
- Object key: `k_ctx = HKDF(ikm=WK_e, salt=salt (32 B random per object), info=P‖"context\0"‖object_id)` with the
  current workgroup epoch `e` (04-crypto.md §3; `WK_e` is held by members and by devices assigned to the workgroup -
  "keys like the other contents of the task").
- Chunk `i`: `nonce12 ‖ AES-256-GCM(k_ctx, chunk, AAD = P‖"context-chunk\0"‖canonical({"index":i,"object":id}))`.
- Manifest (canonical JSON, clear): `{"v":1,"object","org","wg","task","session","author","epoch","salt","chunks",
  "size","digest","ts"}` where `size` = sum of the chunk ciphertext lengths and `digest` = b64u SHA-256 over the
  concatenation of the SHA-256 of every chunk ciphertext in index order.
  `sig = Ed25519_device(P‖"context\0"‖
  canonical(manifest))` by the authoring device.
- The hub sees only IDs, epoch, sizes, counts, digests and times (added to 04-crypto.md §7).
  Plaintext exists only on
  the execution device (runner scratch, 0700, removed after use) and inside the VMs of the workgroup.
- A reader (runner of the restoring device) checks: the manifest signature with the author device's key from its
  verified membership log of the org, the author was assigned to the workgroup (log), manifest `org/wg/task` equal
  the restoring session's, `chunks`/`size`/`digest` equal the downloaded chunks, every chunk decrypts (AEAD), the
  decompressed archive passes tarsafe and `context.json` names the same `task_id` and a `session_id` of that task.
  Any failure is `context_invalid` (fallback, §7).
  The hub can withhold or roll back to an older checkpoint of the
  same task (like any withheld event); it cannot forge or read one.

### 4. When checkpoints are taken (runner, continuous)
For main sessions (depth 0) the runner takes a checkpoint when the guest reports `idle`, `suspended`, `stopped` or
`failed` (the guest keeps directories after an end, so this works after the agent ended), and every
`context_interval_s` (default 600 s) of work while the session is `working` (since 2026-12-14 counted from the start
of the turn - the guest's `prompt_accepted` after the turn before ended, never a prompt typed into an open turn or a
guest `working`, which may come in the middle of a turn - when
the checkpoint before was taken, not across the idle time before it), and before a VM is stopped, deleted or replaced
by a new golden (bounded wait; a due checkpoint stays due until the VM runs again or is gone).
One checkpoint per
session runs at a time; a take reads its request again right before the export, so requests that arrive until then
are coalesced into it, and a request that arrives while its export runs (the end of a turn during a periodic export)
stays due after that take and is taken next, so the turn's end is never left to the next checkpoint.
Export and upload are separate steps:
exports of several sessions run in parallel (bounded), uploads in the background; hashing, compression, encryption
and file writes run outside the event loop.
A checkpoint whose transcript and workspace members are identical
(digest over those members only, not over `context.json`; since the addendum of 2026-12-12 also over the `unsaved` of
`context.json` and the `git.json` of an older guest, and an identical export is skipped only when the state of the
checkpoint it equals is known, `archive_state`) to the session's previous one is not uploaded again.
The
runner keeps the newest encrypted checkpoint of each task in its home (`contexts/`, sealed chunks and manifest as
uploaded; at most `context_cache_bytes`, default 20 GiB, for all objects, the newest of each task kept) so that a
restore on the same device needs no download and a checkpoint not yet uploaded (hub unreachable, quota) is not lost;
upload is retried with the outbox backoff.
A hub without the routes (`404` on the route) gets no uploads, only the
newest local copy is kept.
An upload the hub no longer knows (`404`, the 6 h expiry) is discarded and the checkpoint
becomes due again under a new object ID.
(Amended by ADR-776: the cached checkpoints and logs of a closed task leave
the device once the hub holds its newest checkpoint; a refused one holds that wipe and is never deleted silently.)
Subagent sessions are not checkpointed: they end
with their parent, and the parent's transcript holds their reports (decisions/KOR-33).
(Amended 2027-01-02 by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md), rule [E-109](../KONZEPT.md#e-109):) the sentence "Subagent sessions are not checkpointed: they end with their parent" is replaced for the target design.
Every subagent gets a final archive at the hub before its device removes anything of it, and a child no longer ends with its parent.
Built with pull request #5835 (amendment of 2027-01-02 below): the final checkpoint of a subagent is taken when it ends, and none while it lives.

### 5. Hub storage and API
- Tables `hub.context_object` (object ID, task, session, org, wg, author device, epoch, chunk count, size, digest,
  manifest + signature, state `uploading`/`complete`, created/completed times; foreign key to `hub.task` **on delete
  cascade** - a checkpoint is deleted with its task) and `hub.context_chunk` (object, index, ciphertext `bytea`,
  SHA-256).
  PostgreSQL keeps chunks transactional and inside the existing backup.
- Device API (signed; upload and commit: the calling device is assigned to the session's workgroup **and** the main
  session runs or ran on it, rule E7):
  `PUT /v1/device/contexts/{object}/chunks/{index}` `{session_id, ct}` (idempotent for identical bytes, `409
  id_conflict` otherwise; an optional `size` of the whole object lets the hub refuse an object above its limit before
  it stores a chunk, [ADR-111](111-bounded-hub-storage.md) addendum "a refused checkpoint stores nothing"); `POST /v1/device/contexts/{object}/commit` `{manifest, sig}` (verifies signature, session,
  chunks, digest; marks `complete` atomically; idempotent; one commit per task at a time); `GET
  /v1/device/contexts/{object}` → `{manifest, sig, created_at, completed_at}` and `GET
  /v1/device/contexts/{object}/chunks/{index}` → `{ct}` for any device assigned to the workgroup (a restore may run
  on another device).
  An upload in progress or an object of another workgroup is never listed or downloadable.
- **Order.**
  "Newest" is (creation time of the checkpoint's session at the hub, object ID UUIDv7) descending
  everywhere - the list, the device state and the pruning; never a device clock or the time of the commit, so a late
  upload of an earlier session never supersedes its successor's (review amendment 10).
- `GET /v1/device/state`: a main session item names `resume_from` (the task's previous main session, **on any device**
  - the same-device condition of 03-api.md §4.6.3 is removed) and `context` `{object_id, session_id, created_at,
    size}` = the newest complete checkpoint of the task's main sessions (`session_id` tells the runner whether it is the
    final checkpoint of `resume_from`, §7).
    Old runners ignore the new field (the device
    state is read with tolerant field access) and keep their fresh-start behaviour; new runners on an old hub see no
    `context` and fall back (§7) - forward and backward compatible.
- Browser and agent (KOR-24 parity: the same documented API without a browser): continuing is the existing
  `POST /v1/tasks/{task}/prompts`; `GET /v1/tasks/{task}/contexts` (`task:read`) lists the checkpoints' metadata;
  `GET /v1/sessions/{id}` and the session rows carry `context_restore` (`restored`, `fallback` or null) and
  `context_reason`.

### 6. Quotas and deletion (settings with generous defaults, PROJECT.md 13/14)
Hub (HOT-37, [ADR-111](111-bounded-hub-storage.md) §1: a checkpoint holds no workspace since the addendum of
2026-12-12 - before, only what git did not hold -, and a closed
task's checkpoints go after `AGENT_HUB_CONTEXT_CLOSED_DAYS`, default 30 days):
`AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` (default 32 MiB per checkpoint since 2026-12-08, 8 GiB before; a checkpoint
only - a log of ADR-080 had its own `AGENT_HUB_LOG_MAX_OBJECT_BYTES`, default 8 GiB, which bounds nothing since the
hub stores no log, ADR-080 addendum of 2026-12-12),
`AGENT_HUB_CONTEXT_KEEP` (default 1 complete
checkpoint per task, the one a continuation needs; 3 before HOT-37 part 2; older ones leave the live tables when a newer one completes, never one pinned for a successor; since rule
[E-66](../KONZEPT.md#e-66) they move into `hub.context_object_removed` / `hub.context_chunk_removed`, ADR-111 §7), `AGENT_HUB_CONTEXT_ORG_BYTES` (default
200 GiB per organisation; refusal `413 quota_exceeded` with the numbers; the hub writes the audit row
`session.context_refused {reason, scope, limit, used, requested, piece, declared?}` (`piece`: the position of the refused
chunk; `declared`: the object size the chunk declared, [ADR-111](111-bounded-hub-storage.md) addendum "a refused checkpoint stores nothing"); the runner keeps the
local copy and a restore on the same device uses it; after a refusal of scope `object` the runner sends no later checkpoint of the same session above
that limit - it stays local the same way, with the log line `upload_skipped`, so the audit row names each such
session at its first refusal; amended by ADR-776: after the task's close that copy holds the task's wipe, which fails
loudly as `held_upload` a day after the close), uploads without a new
chunk for 6 h are removed by a job.
(Amended 2027-01-02 by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md), rule [E-109](../KONZEPT.md#e-109):) "default 1 complete checkpoint per task" is replaced for the target design by one complete archive per conversation.
The archive of the main session and the archive of each child of a task then stand side by side; how long the archives of children stay is an open point of ADR-5806.
Built for subagents with pull request #5835 (amendment of 2027-01-02 below): the hub keeps `AGENT_HUB_CONTEXT_KEEP` complete archives per subagent session beside the checkpoints of the task's main sessions, which are kept per task as before.
Amended 2026-12-14 (the owner's decision B, migration `20261214164822_narrow_archives`, ADR-111 addendum B): the chunks
of a removed checkpoint that a newer complete checkpoint of its session supersedes are deleted without a copy; the last
checkpoint of each session keeps its chunks in `hub.context_chunk_removed`, and every removed object its row in
`hub.context_object_removed`.
Amended by [ADR-3022](3022-what-the-hub-stops-keeping.md): `hub.context_chunk_removed` keeps the chunks 72 hours; the row of the object stays.
Runner: workspace limit `context_workspace_bytes`
(default 4 GiB), transcript limit `context_transcript_bytes` (default 4 GiB).
Reaching a limit gives a clear message
(audit row, metric, log line), never a silent loss of older checkpoints.

### 7. Restore (runner) and the reported emergency path
- A new main session whose desired entry names `context`: when `context.session_id` is not `resume_from`, the final
  checkpoint of the previous session is still due; the runner waits for it (same device: the local checkpoint, sealed
  locally is enough; another device: it reads the device state again) up to `context_wait_s` (default 180 s) and
  then continues with the newest available one and says so (`stale`, review amendment 1).
  The request amender
  fetches the checkpoint (local cache first - a copy that fails verification falls back to the hub's - else the hub,
  with backoff up to `context_wait_s` for transient errors; `404`, an invalid object or an incompatible version
  fail at once), verifies and decrypts it (§3; the author must have been assigned to the workgroup at the log state
  of the checkpoint) into a 0700 scratch directory, checks compatibility (`agent_kind` equal; the target Claude Code
  version must be equal to or newer than the highest `version` in the transcript - older versions silently skip
  unknown entry types; an unparseable version is `version_incompatible`), stages it in the target guest
  (`POST /v1/contexts/{session}/stage`, root-only staging directory, only the files of that `claude_session_id`; the
  rewriting and the ownership change happen there, with their own timeouts) and sets `restore {claude_session_id,
  object_id}` in `POST /v1/sessions`, which then only moves the staged tree.
  The guest moves the staged transcript into the new session's Claude directory
  under the slug of the **new** work directory, replacing literally `/srv/sessions/<old>/` by `/srv/sessions/<new>/`
  and the old slug by the new one in the transcript and in the file names of the companion directory (without it the
  model sees the old directory and a "(was …)" note; entries are never filtered or reordered - filtering broke a
  compacted transcript in the spike), the workspace into `work/`, owned by the session user, and starts
  `claude --resume <claude_session_id>`.
  (Replaced by the amendment of 2027-01-02, pull request #5841, below: the new session's program sees its session directory under the old session's ID, so the transcript keeps its slug and its paths and nothing in it is replaced; the literal replacement remains only for a sandbox that already exists and for an archive whose work directory has another form.)
  The session learns in **one** sentence what changed (a new VM or device only
  when it changed, checkpoint time and whether it was the newest, workspace restored fully, partly or not, a work VM -
  KOR-29 - must be requested again): the runner sends it as `restore.note` of `POST /v1/sessions`.
  It does not go
  into the harness file: Claude Code keeps the system prompt of a conversation in its transcript and ignores
  `--append-system-prompt-file` on `--resume` (KOR-33 E2E), so a resumed model still sees the facts of its first
  start.
  The guest keeps the sentence, with the current session facts the conversation does not know (platform
  session ID, task, limits, ...), as a pending notice in the session's root-only state and attaches it once to the
  first decorated hook answer of the resumed conversation (`additionalContext` of `PreToolUse`, `PostToolUse` or an
  accepted `UserPromptSubmit`, 05-runner.md §§5.5, 8); a suspend and resume on the same VM is told the facts that
  changed in the same way.
  The transcript itself is never replaced or summarised.
- A suspended session whose VM is gone (deleted, replaced by a new golden, another VM of the workgroup) is restored
  the same way under its own session ID instead of failing with `vm_start_failed`; its new `vm_id` is stored only
  after the create succeeded.
  A restore into a guest that still has a suspended session of that ID (A → B → A)
  replaces its directories.
- The guest's workspace scanner takes the restored tree as its baseline (it starts after the restore, HOT-06's rule):
  a restore never produces `session.file` events for restored files.
- **Emergency path only:** when no checkpoint exists for a task that had an earlier session (`context_missing`), or
  the checkpoint cannot be used (`context_invalid`, `context_unavailable` - hub/cache unreachable after retries,
  `version_incompatible`, `restore_failed` - the guest refused the stage or the start with `--resume` failed;
  `model_family_changed`, ADR-791 - the checkpoint's session was served across provider families;
  `context_overflow`, ADR-064 section 1a - the checkpoint's session failed because its conversation no longer fit the
  model's context window, even after compaction), the
  session starts fresh with the earlier harness line telling it to read the task's messages, and the runner sends
  the audit row `session.context_fallback {reason}`; the hub stores it on the session (`context_restore=fallback`,
  `context_reason`), counts it (`agent_hub_session_context_total{result,reason}`) and the web shows "This task was
  continued by a new AI because …" on the task.
  A successful restore sends `session.context_restored {object_id,
  workspace, stale}` once the guest reports `agent_starting`; the hub stores `context_restore=restored` and, for
  `workspace` `partial` or `omitted`, `context_reason` `workspace_partial`/`workspace_omitted`, which the web shows
  ("Continued with the full conversation; the workspace was only partly restored" / "… was too large and was not
  restored").
  A `--resume` start that fails in the start window of a restored session is marked `restore_failed`;
  the session stays final and "Retry" applies (sessions are never revived).
  Never silent.

### 8. Pull request → task (idea 40 sentence 1, needed by idea 41)
Repository and PR number are confidential.
The relation is stored as an opaque tag:
`hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)`, `tag = HMAC-SHA256(HKDF(ikm=WK_e,
info=P‖"pr-link"), canonical({"number":n,"repo":"<owner>/<name> lower case"}))`.
The runner registers it after a
successful `github.create_pull_request` (`POST /v1/device/pr-links`); a member or the user's agent who knows repo
and number and holds `WK_e` asks `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` (`wg:read`) → `{task_id,
session_id, created_at}` (each epoch it holds).
The button on the PR (idea 41) is a later package.

### 9. Interfaces kept open
- KOR-31 (credit exhausted → "controlled stop, resumable"): stopping a session with `session.control {action:"stop"}`
  now always leaves a checkpoint (§4, taken at `stopped`); the next prompt after a credit restores it (§7).
  The
  billing package only needs to stop instead of failing; no extra resume mechanism.
- Idea 44 / AUD-04 N6 (device failure): the checkpoint is device-independent; failover only has to place the next
  main session on another device - the restore path is the same.
- KOR-29: the work VM is not part of the context; after a restore it is requested again.

## Review amendments

An independent review (security, zero-knowledge, data loss) of the first implementation led to these changes, all
reflected above:

1. A follow-up right after a stop or close waits a bounded time for the final checkpoint of `resume_from` and marks a
   restore from an older one as `stale` (§7).
2. VM stop, deletion and golden replacement take due checkpoints first; due checkpoints are never dropped; export
   and upload are separate, exports run in parallel (§4).
3. Transient fetch errors are retried with backoff up to `context_wait_s`; only `404`, invalid objects and
   incompatible versions fall back at once (§7).
4. A suspended session moved to another VM stores its new `vm_id` only after a successful create (§7).
5. The workspace keeps execute bits, empty directories and internal links; omissions are counted and reported as
   `workspace_partial`/`workspace_omitted` to the session and the user (§§2, 7).
6. A chunk refused for a quota is audited by the hub (`session.context_refused`); the device keeps and uses its
   local copy (§§4, 6); after the task's close it holds the task's wipe (amended by ADR-776).
7. An upload the hub expired is discarded and taken again under a new object ID (§4).
8. Hashing, compression, encryption and file writes run outside the event loop; buffers are bounded (§4).
9. The heavy restore work happens at the stage with its own timeouts; the create only moves the tree (§7).
10. Checkpoints are ordered by (creation of their session at the hub, object ID) everywhere (§5).
11. Unchanged checkpoints are detected by a digest over the transcript and workspace members only (§4); since the
    addendum of 2026-12-12 also over `unsaved` and an older guest's `git.json`, and skipped only when the state of the
    checkpoint they equal is known.
12. The local cache limit covers all objects and keeps the newest of each open task (a closed task's leave with its
    wipe, amended by ADR-776); an old hub gets no uploads (§4).
13. Transcript lines are not parsed at export; only an incomplete last line is cut (§2).
14. A restore replaces the directories of a suspended guest session of the same ID (§7).
15. A failed `--resume` start stays "Retry"; it is marked only inside the start window of a restored session (§7).
16. `session.context_restored` is sent only after the guest reports `agent_starting` (§7).

Lower-ranked findings (author assignment at the log state, fallback from a damaged cache to the hub copy, staging
only the conversation's files, guarded number parsing, a headroom derived from the file count, the "new VM" sentence
only after a change) are fixed as well.

## Addendum 2026-12-08: the file history stays out of a checkpoint
Owner rule of 2026-12-08 ([E-67](../KONZEPT.md#e-67)): the hub stores what it needs for its work and nothing twice,
never what GitHub also holds or what the database holds already - and it deletes nothing.
Claude Code's
`file-history/<claude_session_id>/` holds a copy of every file its agent edited, taken before each edit, for Claude
Code's own rewind of files.
It is not the conversation, a `--resume` does not read it (spike KOR-33: only the JSONL is
required), and what it copies is the workspace of earlier turns, whose current state the checkpoint carries anyway.
Measured on 2026-12-08: the largest checkpoint (1585 MiB, uploaded every ten minutes) was 95 % file history (1.5 GB, 732
entries) against a conversation of 21 MB.

1. The guest no longer exports it (`agent_guest.contexts`); `context.json` `transcript_files` no longer names it.
2. The runner leaves `transcript/file-history/**` out of every archive before it seals it (`gitpart.HISTORY`), so the
   archives of guests that still export it - every VM until its golden is replaced - lose it too.
   (Until the addendum of 2026-12-12; since then every archive passes `gitpart.strip` instead, which leaves out the
   file history and every `work/` member and writes `git.json` v2 whenever the session has a repository, point 2 of
   that addendum.)
   Every archive
   therefore passes `gitpart.reduce`, also one without a git base (before, only archives with a base did); an archive
   without a base gets no `git.json`, as before.
   The log line `checkpoint_taken` names `history_files` and
   `history_bytes`.
3. A stage still accepts the file history in an older archive, and a restore from such a checkpoint puts it back as
   before.
   A session restored from a newer checkpoint has no file history of its earlier turns: Claude Code's rewind
   of files reaches back only to the restore.
   (Until the addendum of 2026-12-12; since then a checkpoint holds no workspace - the restored workspace starts
   empty, the session checks its repositories out from git and the note names what git did not hold, points 3 and 4
   of that addendum.)
   The conversation, its tool results, todos and the workspace are complete,
   except the bundles of `github.bundle`, which the restore names to fetch again (ADR-111 addendum 2026-12-08, point C).
4. Nothing stored is changed or deleted: checkpoints already at the hub keep their file history until a newer
   checkpoint of their task replaces them under the rules of §6 that apply today.

## Addendum 2026-12-12: a checkpoint holds no workspace
Owner decision of 2026-12-12 ([E-67](../KONZEPT.md#e-67), sharpened): „agent hub soll keine code kopieren speichern,
das macht git“.
**The hub stores no copies of code** - no copy of code or of a repository's files in any form, also not
encrypted, also not in part, without exception.
Git (GitHub) holds the code.
This replaces the rule "a checkpoint holds
only what git does not hold" of [ADR-111](111-bounded-hub-storage.md) §1, which still stored the changed, untracked,
unpushed and `.gitignore`d files of the workspace.
Measured on 2026-12-12 (production, read-only): `hub.context_chunk`
28 GB live (39,161 complete checkpoints of 1,076 tasks, the largest 454 MB) and `hub.context_chunk_removed` 33 GB.

1. **Content.**
   A checkpoint (§2) carries `context.json`, the transcript (`transcript/...`, without file history) and,
   as the second member, `git.json` v2: `{"v": 2, "repos": [{"dir", "repo", "branch", "commit", "head"}]}` - per
   repository directory the repository, the branch of its newest push (null for a checkout at a commit), that pushed
   commit, and `head`, the newest commit made from the directory with `github.commit` after it that no push moved a
   branch to (null when there is none; GitHub holds it, no branch names it).
   No file content, no blob list: the
   restore needs neither.
   Never a `work/` member.
   The transcript stays whole: by the owner's decision a checkpoint
   holds only what the hub needs to continue a session - the conversation (transcript) and the session metadata -, and
   the conversation is the only place where file contents the session read or wrote remain (tool results such as the
   output of a read, tool inputs such as the text of a write, the tool results of its companion directory), encrypted
   and never as a workspace or repository.
   `context.json` names `workspace: "none"`, the workspace's file count
   and bytes, and `unsaved` (point 4).
2. **Guest and runner, at once for every VM.**
   A guest with the change `CONTEXT-NO-WORKSPACE` exports no workspace
   (`agent_guest.contexts`); the runner sends it the trees of the session's repositories (`gittree.tips`: the blobs of
   each directory's newest commit) so it counts `unsaved`.
   An older guest still exports its workspace into the runner's
   scratch directory; the runner counts `unsaved` from it and leaves every `work/` member out before it seals anything
   (`agent_runner.contexts.gitpart.strip`), as it leaves out the file history (addendum of 2026-12-08).
   There is no
   switch: from the runner's release on, no checkpoint of any VM holds a workspace.
   Nothing goes into the device's blob
   store any more (`gitpart.Blobs`); it only ages out.
   A guest with the change that gets no trees (an older runner; more
   than `TREE_DIRS_MAX` repository directories; more than `TREE_FILES_MAX` paths in all; a request body over
   `TREE_REQUEST_BYTES`; a repository whose commit's tree the runner does not know, `gittree.record_unknown`; the
   export asked again without them after the guest refused the request with them as too
   large, `413 size_exceeded` - the list of 05-runner.md §3.6, `workspace_incomplete`) writes `workspace: "omitted_too_large"` with zero counts and without
   `unsaved`: nothing was counted.
   An older runner then names the workspace as not restored and holds a switch of the
   VM to a new golden; this release records the checkpoint as `git_unsaved`, not counted.
   Never `empty`, which an older
   runner would take for a complete workspace (no note, no hold) - a silent loss on a rollback.
3. **Restore: the code comes back from git, through the session's own `github.checkout`.**
   The conversation is
   restored with `claude --resume` as before (§7); the workspace starts empty.
   The `restore.note` names, for every
   repository of `git.json`, the operation to make - `github.checkout` of the repository with `ref` its branch (the
   commit it held at the checkpoint named for comparison), else at its commit -, and an unpushed `head` to
   `github.push` to the branch first.
   The restore also writes `restore-references.txt` into the new workspace (a
   `work/` member of the archive the guest stages: every repository with its checkout and push, references only, no
   content, never counted as unsaved); a note too long for every repository (4096 characters) names the loss first,
   then every repository in a short form, else that file - never a cut statement.
   The restored session adopts the references (`gittree.adopt_references`), so its
   next checkpoint names them again until it checks the repositories out.
   The retention (`gittree.prune`, rows
   untouched for 30 days) drops only `runner.git_tree` rows of sessions that ended or that the runner no longer has,
   never those of a session that has not ended - an idle or suspended one gets no periodic checkpoint and a resume in
   place no restore, so nothing else would keep them; every checkpoint also refreshes the rows it names
   (`gittree.touch`).
   As a second safety the runner keeps the references of each session's newest checkpoint
   (`context_session.checkpoint_refs`, runner migration `20261212201800_checkpoint_references`; references only, no
   content): a session whose rows are still gone adopts them again at its next checkpoint.
   **Decision and reason.**
   Considered: (a) the hub or the central executor performs the checkout into the new
   session's workspace before the agent starts; (b) the note tells the session exactly which repository, branch and
   commit to check out, and the session requests `github.checkout`.
   Chosen: **(b)**.
   A runner holds no credential
   (rule E-62, [ADR-538](538-a-runner-is-only-hardware.md)), so the runner cannot fetch the code itself.
   Variant (a)
   would need a second path into a workspace besides the operation pipeline: an operation no session requested, run
   before the VM's session exists, with its own identity resolution, rights check, audit and failure handling - and a
   failure there (GitHub not connected, the account's quota, a repository the identity no longer reaches) would have no
   one to report to but a note.
   `github.checkout` already does all of this for every checkout: it resolves the task's
   GitHub identity, checks the owner's rights, records the base the next checkpoint names, and its refusal reaches the
   session as an operation answer it can act on (connect, ask a person).
   It works on any device after a device failure,
   because it needs nothing of the old device.
   The cost - one operation per repository at the start of the restored
   turn - is the same request (a) would make.
4. **What can be lost - named, never silent.**
   `unsaved` of `context.json` (`gitpart.Unsaved`, at most 50 paths and
   complete counts, never content): `changed` - files of a repository directory whose content is not the blob of their
   path in the newest commit (`head`, else the pushed one), or that git does not track (untracked rebuildable
   directories such as `node_modules` excepted); `deleted` - paths of that commit the directory no longer has;
   `outside` - files outside every repository directory (notes, build output, `.env`; the bundles of `github.bundle`
   and rebuildable directories excepted); `unread` - entries the walk could not read (special files, files of another
   owner, unreadable files or directories; of an older guest the entries its export left out), with their paths -
   except a file or directory whose name the path rules refuse (a control character, DEL, a backslash, a name that
   is no UTF-8, a path over 4096 characters): it is counted without its path, which no `rel_path` can carry.
   A
   link counts like a file whose content is its target, as git keeps it, so a tracked link is never reported deleted.
   An unreadable file never fails the checkpoint.
   The note names them ("Lost because git did not hold them ..."), or
   says that they could not be counted.
   The checkpoint's state is `git` (nothing unsaved) or `git_unsaved`
   (`runner.context_session.checkpoint_state`); a paused session with `git_unsaved` holds a switch of its VM to a new
   golden (`workspace_incomplete`, ADR-093 section 1), so no golden switch drops unsaved work unseen.
   The harness rules
   tell every session to commit and push as it goes (draft pull request first, "A task that changes a repository").
5. **The web and the audit.**
   `session.context_restored` names `workspace` `git` or `git_unsaved` and `unsaved` (the
   number of files, null when not counted); the hub stores `context_reason` `workspace_from_git` or `workspace_unsaved`
   (hub migration `20261212145950_context_reason_from_git`), and the task shows "Continued with the full conversation;
   git held all of the work ..." or "... the code comes back from git, but changes that were not committed and pushed
   are lost".
   The first holds in every case `git` covers: a session without a repository, and an unpushed `head` -
   GitHub holds that commit, and the note names the push to make.
   A hub names that
   it knows them with `contexts.api` 2 in its device state; an older hub gets `full` or `partial` and no `unsaved`.
6. **Older runners.**
   A checkpoint of a runner of this release (`workspace: "none"`, `git.json` v2) cannot be restored
   by an older runner: its archive check refuses both, so that start takes the reported emergency path
   (`context_invalid`).
   Runner devices are updated together with the hub (ADR-111), so a task does not move between
   runner versions in practice.
   The restore of this release leaves `git.json` out before the guest's stage, which takes
   only `context.json`, `transcript/` and `work/`; the reference stays with the runner (`gittree.adopt_references`).
7. **Existing data.**
   Nothing stored is changed or deleted (rule [E-66](../KONZEPT.md#e-66)): checkpoints sealed before
   keep their workspace part until a newer checkpoint of their task replaces them under §6, and a restore from one works
   as before (`gitpart.expand` for `git.json` v1, the guest's `stage` still takes `work/`).
   The cleanup of the stored
   copies is the business of [ADR-111](111-bounded-hub-storage.md) and its umbrella work, not of this addendum.
8. **Other storage.**
   The rule covers every store of the hub, not only checkpoints: events, journal records, logs and
   results carry no file contents either (the journal events `session.file` and `session.tool` are changed by their own
   pull request).

## Addendum 2026-12-12: a checkpoint holds no picture
Owner decision of 2026-12-12: pictures do not belong in the hub database, the hub stores no pictures of the browser or
the screen.
A checkpoint carried them in two ways: the workspace held the screenshots of the platform browser and of the
work VM's browser, and the conversation file held every picture the agent looked at (a `Read` of an image, the answer
of a screenshot tool, a pasted image) as base64.
Since the addendum "a checkpoint holds no workspace" of the same day
(above) a checkpoint holds no workspace at all, so its conversation is the only place left that can hold a picture.

0. **The hub decides the rule; the devices apply it** (ADR-820, E-76).
   The hub sends it in the desired state as
   `contexts.exclude` (`agent_hub.contexts.device_state.EXCLUDE`, contract `guest/objects.json#/$defs/context_exclude`):
   `screenshot_dirs`, `download_dir` with `picture_suffixes`, `screenshot_tools` and `image_placeholder`.
   The runner
   passes it on unchanged with every export order (`POST /v1/sessions/{id}/context/export` `exclude`; for a guest with
   `CONTEXT-NO-WORKSPACE` inside the body it builds with the trees, `agent_runner.contexts.offload.export_body`;
   `agent_runner.contexts.checkpoint.exclude_rule`) and orders no export without it (postponed, `export_refused
   error=decision_missing cause=contexts.exclude`); the guest applies only the rule of the order
   (`agent_guest.contexts.Exclude`) and refuses an order without it (`400 request_invalid`, cause `decision_missing`).
   A guest of an older golden (without `CHECKPOINT-EXCLUDE`) knows no rule: the runner applies the hub's rule to its
   archive (`agent_runner.contexts.gitpart.strip`: every picture of a conversation line becomes the placeholder; its
   workspace members leave anyway, the addendum above), and without the hub's rule it takes no checkpoint either.
1. **The workspace parts of the rule.**
   `screenshot_dirs` - today `.browser/screenshots` (`browser_screenshot`) and
   `.workvm/screenshots` (`workvm_browse`) -, every file below `download_dir` (`.browser/downloads`,
   `browser_download`) whose suffix is one of `picture_suffixes` (PNG, JPEG, GIF, WebP, SVG, ...), and every file a
   tool of `screenshot_tools` wrote, at whatever path the agent chose (`Exclude.picture_path`): the guest forwards
   these tools and stores the runner's answer, which names the written file (`file.path`, `screenshot`), and records
   that path for the session (`agent_guest.screenshots`, `guest_meta` `screenshots:<session>`, sealed with the
   session's journal key, removed by the purge).
   A checkpoint holds no workspace, so these parts leave nothing out of
   it; they apply to the other export into the hub's storage (point 5).
   Such pictures in the workspace are counted in
   `unsaved` like every other file git does not hold, and the restore note names them as lost - never silently (the
   addendum above, point 4).
2. In every conversation file (`.jsonl` of §2 point 2, the subagents' files included) each line with a picture is
   written again without it (`agent_guest.transcript.without_pictures`): a content block `"type":"image"` of a message
   or tool result becomes a text block with the rule's `image_placeholder` (today `[image not stored: the hub stores
   no pictures]`), any other object `"type":"image"` (Claude Code's `toolUseResult` of `Read`, an MCP result) keeps its
   shape with its `base64`/`data` replaced by that text, and a line that names a picture but is no JSON is left out.
   Every other line keeps its bytes; the JSON of a rewritten line stays valid, so a `--resume` loads the conversation.
   The transcript limit (§6) applies to the cleaned files.
   This is the one change of the transcript besides the cut
   after its last line feed: the addendum above keeps the transcript whole as the place of the file contents a session
   read or wrote, and a picture is no file content the hub may keep.
   - **The conversation's other files** (Review 2 of #1041): a tool result Claude Code saves in the companion
     directory because it is too large for its line (`tool-results/...`), and the todo lists, hold no picture either
     (`agent_guest.transcript.companion_without_pictures`): a file with a suffix of the rule's `picture_suffixes` is
     left out, a file that is one JSON value has its objects `"type":"image"` replaced as in a line, and every picture
     written as a data URL (`data:image/<type>;base64,...`) becomes the placeholder; a file that names a picture and is
     larger than `COMPANION_CLEAN_MAX` (64 MiB) is left out instead of being cleaned in memory.
     The limit counts the
     cleaned file.
     For a guest without `CHECKPOINT-EXCLUDE` the runner does the same in `gitpart.strip`.
   - **Pictures of tool results reach the conversation only as image blocks** (Review 2 of #1041): the guest's MCP
     server gave every tool result to the agent as one text block, so a picture inside the result - the `image
     {format, data}` of the operation result of `host.browser.screenshot`, the laptop bridge, up to 160,000 base64
     characters - stood as base64 in the conversation line, where no object `"type":"image"` marks it.
     The guest lifts
     every such picture (an object of exactly `format` `png`/`jpeg` and `data`) out of the JSON text and hands it to the
     agent as an MCP image item after the text; the text names it `{format, image_item}` (`agent_guest.mcp._result`,
     contract `mcp/tools-call.result.json`; at most 8, a further, oversized or malformed one `{format, omitted:
     true}`).
     Claude Code writes such an item as an image block of the tool result and of its `toolUseResult`, and the
     rule of this point replaces both.
     The agent still sees the picture.
3. The archive is sealed before it reaches the hub (§3), so the hub cannot see a picture and cannot refuse one: it
   decides the rule, and the guest applies it at the export (tests: `tests/platform/guest/sessions/test_contexts.py`,
   the real export through the control route and the stage of its archive; `tests/platform/hub/device/test_state.py`
   for the section; `tests/platform/runner/contexts/test_checkpoint.py` for the order and
   `tests/platform/runner/contexts/test_gitpart.py` for an older guest's archive).
   A hub without the rule gets no new
   checkpoints from a runner of this release until it is updated (hub first).
4. Nothing stored is changed or deleted (E-66): checkpoints already at the hub keep their pictures until a newer
   checkpoint of their task replaces them under the rules of §6.
5. **Every other workspace that goes into the hub's storage takes the same rule.**
   Since the ADR-631 addendum of 2026-12-12 no other workspace reaches the hub: the handover of test runs and CI
   checks is withdrawn and `agent_runner.handover` is gone; the rest of this point records the state until then.
   The only other one was the copy of a
   `test.run` handed to a device with room (ADR-631 §8, `agent_runner.handover.runs.copy_for`, an object of kind
   `workspace`): the runner exports it with the hub's `exclude` (`POST /v1/sessions/{id}/files/export` `exclude`), and
   the guest leaves out what the rule names, the recorded files of the listed tools included.
   Without the rule the
   copy is not made (`handover_copy_refused error=decision_missing cause=contexts.exclude`) and the run stays on its
   device; a guest without `CHECKPOINT-EXCLUDE` refuses the field and the run stays there as well.
   The guest names how
   many entries the rule left out (the manifest's `excluded`); above zero the copy is not made either
   (`handover_copy_refused reason=pictures_left_out`): a handed-over run never gets another workspace than the local
   run.
   The CI handover
   (`agent_runner.handover.ci`) uploads the head archive of a repository commit, not a session's workspace; the other
   files exports (the work VM mirror, the Macs, commits) stay on the device or go to GitHub and take no rule.
6. **Open point for the owner: pictures that come back with `workvm_sync from_vm`.**
   Settled by the ADR-631 addendum of 2026-12-12: the copy of a handed-over `test.run` is no longer made, so nothing
   stores a synced picture any more and neither way below is needed; the rest of this point records the state until
   then.
   A Playwright script in the work
   VM or on a dedicated Mac can save a picture at any path, and `workvm_sync from_vm` brings it into the workspace.
   A
   checkpoint no longer takes it (it holds no workspace, the addendum above); the copy of a handed-over `test.run`
   (point 5) still does when the picture lies outside the places the rule names.
   Two ways would close it; neither is
   built, the owner chooses:
   - **A rule over the picture files git does not hold.**
     A hub rule that leaves out of that copy the picture files
     (by `picture_suffixes`) whose content is not a blob of the pushed commit would not drop the images of a
     repository.
     It would drop every picture git does not hold: the Playwright screenshots, but also a new or changed
     image file of the work not yet pushed, which the handed-over run would then miss - so, by point 5, such a run
     would stay on its device.
   - **Recording the synced pictures.**
     The sync reaches the guest as a files import (`agent_runner.workvm.manager`
     `_import`, `POST /v1/sessions/{id}/files/import`); the runner could mark that import as one of `workvm_sync
     from_vm`, and the guest would record the imported files with a picture suffix like the files of the screenshot
     tools (`agent_guest.screenshots`), so the rule leaves them out wherever they lie.
     It drops only what a sync brought
     back, but needs a new field of the import with its compatibility path for older guests on both runner targets
     (work VM and Mac).

## Amendment (2027-01-02, pull request #5835): the final archive of a subagent

This amendment is step 4 of [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (rule [E-109](../KONZEPT.md#e-109)).
It replaces the sentence of §4 that subagent sessions are not checkpointed, and for subagents the sentence of §6 that one checkpoint is kept per task.
Nothing restores from such an archive yet; that is step 5.

1. **What it is.**
   The final archive of a subagent is a checkpoint of its own session, with the content of §2 as the addenda of 2026-12-08 and 2026-12-12 left it: the conversation, `context.json` and `git.json`, no workspace, no file history and no picture.
   It is sealed as §3 says, with `k_ctx` under the current epoch of the workgroup of its task, and the hub holds no key for it.
   No new key and no new key holder exist.
2. **Its key** is the subagent's own session ID (`hub.context_object.session_id`).
   A parent names its child by that ID, so step 5 finds the archive a successor continues from by it.
   Each attempt of a chain of the hub's attempts (`hub.session.retry_of`) is a session with an archive of its own.
3. **When it is taken.**
   The runner marks a subagent due when its guest reports `stopped` or `failed`, or, for an end no guest reported, with its next export round within a day after the end (`store.mark_ended`), and at no other moment: not at the end of a turn, not every interval and not before its VM stops.
   That covers every end: a stop its parent ordered, a stop the hub ordered for a finished job, the end of its parent, and a failure after which the guest still answers.
   The end is the hub's or the parent's order, so the device decides nothing about the moment ([E-76](../KONZEPT.md#e-76)).
   The export runs on the device the subagent ran on, which may be another one than its parent's, and that device uploads it.
4. **What holds the removal on the device.**
   A runner orders with the start of a subagent that the guest keeps its directories after its end (`final_archive`, guest change `SUBAGENT-FINAL-ARCHIVE`).
   The runner releases them (`release`) once the archive is sealed in its cache, or once it is settled that none is taken.
   An unchanged export releases only when the hub committed the archive sealed before or the cache still holds all of it; else it is sealed again.
   The guest then removes them at its next cleanup.
   Until then the guest keeps the subagent, also after an export it handed out and while its disk is short: a device that stops between the export and the seal has no copy, so only the release proves that one exists.
   7 days after its end it goes in any case, as every session does (ADR-539).
   The sealed copy stays in the runner's cache until the hub committed it, as a main session's does, and is removed right after.
   A copy the hub refused for good is never evicted for room and holds the wipe of its closed task, which fails loudly as `held_upload` (ADR-776).
   No other rule lets the device delete an only copy.
5. **Never a silent skip.**
   For every export request of an ended subagent the runner reports once what became of it, as the outbox audit `session.archive`: `taken` with the files git did not hold, `none` with its reason, or later `refused` with the hub's code.
   Reasons of `none` are, among others, a guest that exports nothing for its agent program or no longer holds the subagent (`export_refused:error=…:cause=…`), a start that never reached a VM (`never_started`), a VM that is gone (`vm_gone`), an export above the transcript limit (`export_refused:error=size_exceeded:…`) and attempts that ran out (`export_failed:error=…:attempts=8`).
   A reason holds no part of a path.
   A request that waits is reported when it is settled: one for a workgroup key the device does not hold yet, and one of a runner that has no desired state yet.
   Only a hub that names a `contexts.api` below 5 takes no archive; its subagents are released without an export.
   While the value is missing - a runner that just started, before its first reconcile - nothing is exported, reported or released, the request uses up no attempt, and it is settled once the value is there ([E-76](../KONZEPT.md#e-76)).
   A subagent the hub ends itself - one it never placed, or one whose device is gone - gets `none` from the hub with the end, with the reason `never_placed` or `ended_by_hub` and that of the end; a device that comes back and reports or uploads the archive replaces it.
   So the state stays null only until the device reported, and for a runner before this step.
   The hub keeps the newest state on the session's row, and the audit rows keep every report.
6. **At the hub.**
   The routes of §5 take a subagent's session.
   The limit of one object (`AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB) holds unchanged.
   An archive is marked on its object (`hub.context_object.child`), and a partial index holds the checkpoints without the archives, so the newest checkpoint of a task is found without passing them.
   The archives have a quota of their own per organization (`AGENT_HUB_CONTEXT_ARCHIVE_ORG_BYTES`, 200 GiB by default, refused with scope `archives`) beside the one of the checkpoints (`AGENT_HUB_CONTEXT_ORG_BYTES`, scope `org`): a checkpoint of a main session is never refused because of archives, and its upload never waits for one.
   What an organization uses of each is the sum of a few rows of `hub.context_use`, added by triggers and put together by the next upload (hub migration `20270102140412_context_use`), so the check of a chunk no longer sums every object and costs the same with any number of archives.
   An archive above the limit is refused at its first chunk with `413 quota_exceeded` of scope `object` and stores nothing; it stays on its device as `refused`, and the read shows that state with its reason.
   A commit keeps the newest `AGENT_HUB_CONTEXT_KEEP` complete archives of that subagent and removes only older ones of the same session, which move to `context_object_removed` ([E-66](../KONZEPT.md#e-66)).
   An archive is no checkpoint of its task: the order of §5, the device state's `context` and the pruning of a main session's commit read main sessions only.
   An interrupted upload expires after 6 h, and the objects of a closed task leave after its retention, both as for a checkpoint.
   How long the archives of children stay beyond that remains the open point of ADR-5806.
7. **The read.**
   `GET /v1/tasks/{task}/contexts` answers `archives`: every subagent of the task that ended or was reported about, with `state` (`taken`, `complete`, `none`, `refused` or null), `reason`, `unsaved`, `object_id`, `at` and `retry_of`.
   The share of ended subagents with a complete archive and the count of unsaved files are read from it.
8. **Every program and access alike.**
   Nothing of this reads the agent program, the kind of model access or the rights profile of a subagent ([E-100](../KONZEPT.md#e-100)).
   A program whose guest cannot export its conversation yet gets `none` with the guest's refusal as reason; that is a defect to be closed, as ADR-5806 section 7 says.
9. **No feature switch.**
   The archive is taken wherever hub, runner and guest image carry this state.
   A hub announces it with `contexts.api` 5; a runner takes no export of a subagent for an older hub.
   An older guest image keeps a subagent one hour after its end, as before, and the export is taken in that time.

Consequences:

- The uploads of the fleet grow by one object per ended subagent.
  They are exported and sent after the checkpoints of main sessions, through the upload loop of §4, one object at a time and at most eight per round, on the HTTP lane of large bodies; the outbox carries one audit item per archive.
- An organization may store `AGENT_HUB_CONTEXT_ORG_BYTES` of checkpoints and `AGENT_HUB_CONTEXT_ARCHIVE_ORG_BYTES` of archives; when its archives reach their quota, further ones are refused and stay on their device until the retention of closed tasks makes room, and its checkpoints are not affected.
- Known gaps, each a defect to be closed: a release the guest did not take is not sent again, so that subagent stays on the guest until its task is wiped or 7 days passed; a subagent whose VM was deleted before its export has no archive (`vm_gone`).
- A rollback of the hub to a state before this step is not safe once an archive is committed: the older code reads every complete object of a task as a checkpoint of its main session, so it offers and prunes archives as such.
  An older runner that holds sealed archives lists them as checkpoints of their task in the same way.
  The repair is a new release, not the older one.

## Amendment (2027-01-02, pull request #5841): a restored conversation keeps its work directory

This amendment is the first part of step 5 of [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (rule [E-109](../KONZEPT.md#e-109)).
It replaces the sentence of §7 that the guest moves the transcript under the slug of the new work directory and replaces the old session directory by the new one.
The second part of step 5, a successor of a subagent that starts from the subagent's archive, is not built with it.

**Why.**
A model provider caches the prefix of a request and bills a cached prefix at a fraction of an uncached one.
The work directory stands in the system prompt of the agent program and in the tool results of the history.
The literal replacement of §7 therefore changed the prefix of every request after a restore from its first bytes on: the first request of a restored session wrote the whole history to the cache again instead of reading it.
With the rule of ADR-5806 every follow-up starts a new agent from an archive, so every follow-up would pay that.
This is derived from the code and from the way the cache works; it was not measured before this change (point 8 names the measurement).

1. **Two names for one directory.**
   The session directory on disk stays `/srv/sessions/<session id>`, one per session, and everything the control process does keeps working on it.
   A session created from an archive is shown that directory, inside its own unit, under the ID of the session the archive's `cwd` names: the root of the conversation.
   The unit binds the directory on disk under both names into its otherwise empty `/srv/sessions` and starts the program with the root's name: work directory, `HOME`, the program's configuration directory and the launcher's paths (05-runner.md §4.3).
   The guest records the root in the root-only file `conversation-root` of the session directory (`agent_guest.shown`).
2. **The conversation keeps the paths its program wrote.**
   The stage leaves the root's paths and every file name of such an archive as they are and records the root in the staging; the restore moves the record in with the transcript.
   The conversation lies under the slug of the root's work directory, which is the slug the program computes from the work directory it is started in.
   The checkpoint of a restored session names the root's work directory as its `cwd`, so a chain of restores keeps one root.
   One text is replaced: the archived session's own directory, `/srv/sessions/<its ID>/`, becomes the root's.
   A session that was itself restored can have it in its conversation, because the runner names a file it placed for the window by it and the own name is valid in that session's unit.
   The next unit no longer binds that name, so without the replacement the program could not open the file by the path its history holds.
   Each such text is replaced once, at the next stage; the prompt cache misses once from that place on and matches again afterwards.
   A conversation without such a text is staged byte for byte.
3. **Where the replacement of §7 remains.**
   A sandbox that already exists keeps the name it is shown under for as long as it exists; an archive that names another directory is rewritten into that name at the stage (the return of a session to its own sandbox, review amendment 14).
   An archive whose `cwd` is not `/srv/sessions/<uuid>/work` names no session directory of this guest and is rewritten to the new session's own directory.
   An archive taken before this change names its own session's directory, so it is restored without a rewrite.
4. **Isolation is unchanged.**
   No directory on disk is shared: the only directory bound into a unit is the session's own, under both names, and the session whose ID the shown name is remains invisible to it.
   Every read-only bind below the session directory is made under both names.
   The Landlock rules are made for the shown name and hold for the directory itself, whichever name a path takes.
   A path the program hands to the control process is mapped from the shown name to the directory on disk before a rule judges it; a path that is not mapped lies outside the session's directory on disk and is refused, so a missing mapping is a refusal and never a way into the session the name belongs to.
   The check of a tool call maps at every step of the walk, as the unit's mounts do, so a link that climbs to the shown name with `..` leads to the session's own directory and nothing of the other session takes part in the decision.
   An absolute path below the session directory is the shown one in a journal record: the records of the program's tools hold the program's own text, so the path of a hook decision is mapped back to it before it is journaled, and the record's session ID says whose directory it is.
   A refused path outside the session directory is recorded as resolved.
5. **Every agent program.**
   The first program finds its conversation by the slug of its work directory; the second and the third get the work directory of their thread from the guest, which names the shown one ([E-100](../KONZEPT.md#e-100)).
   A subagent follows the same rule as a main session, so the second part of step 5 needs no further change of paths.
6. **No rollout order.**
   The runner, the hub and the contracts are unchanged; the guest change is `RESTORE-KEEPS-PATH` (`contracts/changes/PR-5841.md`).
   A guest before this change rewrites an archive of a newer guest as it rewrites every archive.
   A session that runs when its guest is replaced keeps its paths until it is restored in a new sandbox.
7. **What still differs across a restore.**
   The first program keeps the system prompt of a conversation, the session rules included, in its transcript and continues with it; changed rules reach it as a notice at the end of the history.
   Outside the platform's paths the prefix still changes with the version of the agent program (its own prompt and tool descriptions), the tools the start offers (access kind and rights profile), the model, the account of the model access, and the lifetime of the provider's cache.
   The second program is given the session rules again with every resumed thread, and the third program gets them ahead of the first prompt after every start; they name the new session's ID.
   The prefix of the second program therefore still differs after a restore.
   That is another mechanism than the path of the work directory; it is not changed here and stays open under [E-100](../KONZEPT.md#e-100).
   The header of a session's view on the web shows a work directory it builds from the session's ID (`web/src/ui/claude-items/countdown.tsx`), so for a restored session it is not the directory the program names; showing that one needs a field of the Agent API and is a later change.
   The session's user name and the path of its harness file are the new session's and appear in the history only where a tool printed them.
8. **Measured with** the cache figures the gateway records per request: the cache read and cache write tokens of the first request of a session with `context_restore` `restored`, before and after the guest with this change is deployed.

## Evidence
Spike KOR-33 (two clones of the golden, Claude Code 2.1.330, model double journalling every request): a transcript
created by user A in VM 1 was resumed by user B (other UID) in VM 2 in another work directory with `--resume`; the
resumed request contained every earlier turn and the session ID stayed the same (the file is appended to;
`--fork-session` would create a new ID).
Only `projects/<slug>/<id>.jsonl` is required.
The `version` field is
ignored; 2.0.76, 2.1.300, 2.1.330 and 2.1.331 resumed each other's transcripts without any message (older versions
drop unknown entry types silently).
A 62 MB transcript resumed in 2.8 s, one compacted after 104 MB in 1.3 s;
compacted transcripts resume across VMs.
Damaged lines are never reported.
Details: `decisions/KOR-33.md`.

## Consequences
- Idea 40/43.4/39/§16 hold after stop, failure, VM deletion, more than seven days and on another VM or device (on
  another device from the final checkpoint only when it is within the limit: a final checkpoint above
  `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by default since the ADR-111 addendum of 2026-12-08, stays on the old
  device; the session then continues from the newest checkpoint the hub holds, an earlier one, so the work after it is
  lost, or, without one, by the reported emergency path), and after close within `AGENT_HUB_CONTEXT_CLOSED_DAYS`
  (default 30 days, ADR-111 §1).
- The hub stores opaque objects (checkpoints up to 32 MiB by default, logs up to 8 GiB); quotas and the cascade bound
  them.
- The transcript format is internal to Claude Code and may change; the version rule and the reported fallback keep
  a broken format visible instead of losing the task.
- The `RESTART_LINE` path of RUN-05 stays only as the reported emergency path.

## Alternatives considered
- Keep the same platform session row and revive it after `stopped`: breaks the final states, transitions and audit
  history of 02-data-model.md §2.4.1 for no gain; the conversation identity is `claude_session_id`.
- Store checkpoints as events: events are fanned out to browsers and limited to 256 KiB; checkpoints are device-only
  bulk data.
- Filesystem storage at the hub: outside the transactional backup; PostgreSQL `bytea` chunks of 2 MiB are adequate.
- Summary into a new session: explicitly excluded by idea 40.

## Deviation from DESIGN.md
None beyond ADR-001.
Replaces decisions RUN-05 no. 20 ("a new session never resumes with `--resume`") and the
fresh-session sentence of 03-api.md §4.6.3.
