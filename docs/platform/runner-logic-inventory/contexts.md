# Runner logic inventory: contexts, sync, store, metrics and queries

## Modules

`src/agent_runner/contexts/__init__.py` | none - empty file
`src/agent_runner/contexts/archive.py` | CT-07, CT-20
`src/agent_runner/contexts/cache.py` | none - file I/O only
`src/agent_runner/contexts/env.py` | CT-01, CT-03, CT-13, CT-14, DW-05
`src/agent_runner/contexts/final_archive.py` | CT-01, CT-04, CT-13
`src/agent_runner/contexts/checkpoint.py` | CT-01, CT-02, CT-03, CT-04, CT-05, CT-06, CT-07, CT-10, CT-12, CT-13, DW-05
`src/agent_runner/contexts/gittree.py` | CT-24
`src/agent_runner/contexts/gitpart.py` | CT-08, CT-09
`src/agent_runner/contexts/offload.py` | CT-02
`src/agent_runner/contexts/prlinks.py` | CT-21
`src/agent_runner/contexts/involvement.py` | CT-22
`src/agent_runner/contexts/outcomes.py` | CT-23
`src/agent_runner/contexts/obligations.py` | CT-44
`src/agent_runner/contexts/session_request.py` | none - registers the amender
`src/agent_runner/contexts/restore.py` | CT-14, CT-15, CT-16, CT-17, CT-18, CT-19, DV-04
`src/agent_runner/contexts/session_state.py` | CT-01, CT-16
`src/agent_runner/contexts/shutdown.py` | none - ends own workers
`src/agent_runner/contexts/tasks.py` | CT-02, CT-23
`src/agent_runner/contexts/store.py` | CT-01, CT-04, CT-05, CT-12, CT-15, CT-16, CT-21, CT-22, DV-04
`src/agent_runner/contexts/vm_retire.py` | CT-05
`src/agent_runner/sync/__init__.py` | none - empty file
`src/agent_runner/sync/hints.py` | SE-30
`src/agent_runner/sync/backoff.py` | none - transport reconnect backoff
`src/agent_runner/sync/extensions.py` | none - registry discovery only
`src/agent_runner/sync/codes.py` | none - copied closed lists
`src/agent_runner/sync/http.py` | none - signing, verification, transport
`src/agent_runner/sync/lease.py` | CT-31, RV-01
`src/agent_runner/sync/outbox.py` | CT-26, CT-27, CT-28, CT-29, CT-30
`src/agent_runner/sync/shutdown.py` | none - flush on stop
`src/agent_runner/sync/tasks.py` | CT-28
`src/agent_runner/sync/reconcile.py` | CT-30
`src/agent_runner/sync/resync.py` | none - reports own state
`src/agent_runner/sync/push.py` | CT-25, CT-26, CT-27, CT-29
`src/agent_runner/sync/runtime.py` | none - wiring only
`src/agent_runner/sync/seal.py` | CT-10
`src/agent_runner/sync/ws.py` | AR-02, CT-32
`src/agent_runner/store/__init__.py` | none - empty file
`src/agent_runner/store/cluster.py` | CT-33
`src/agent_runner/store/migrate.py` | none - own schema migration
`src/agent_runner/store/migration_files.py` | none - parsing only
`src/agent_runner/store/pool.py` | CT-33
`src/agent_runner/store/tasks.py` | none - restarts own database
`src/agent_runner/metrics/__init__.py` | none - empty file
`src/agent_runner/metrics/device.py` | none - measures own host
`src/agent_runner/metrics/counters.py` | CT-37
`src/agent_runner/metrics/parsers.py` | none - parsing only
`src/agent_runner/metrics/outbox.py` | CT-36
`src/agent_runner/metrics/sampler.py` | CT-34, CT-35, CT-37
`src/agent_runner/metrics/probes.py` | none - runs probe commands
`src/agent_runner/metrics/tasks.py` | AR-03
`src/agent_runner/metrics/memory.py` | CT-34
`src/agent_runner/metrics/session.py` | none - measuring and reporting
`src/agent_runner/metrics/loopwatch.py` | none - watches own process
`src/agent_runner/metrics/snapshot.py` | none - data classes only
`src/agent_runner/metrics/textfile.py` | CT-37
`src/agent_runner/metrics/vmdisk.py` | CT-35
`src/agent_runner/metrics/vm.py` | none - measures own VMs
`src/agent_runner/metrics/workvm.py` | CT-34
`src/agent_runner/queries/__init__.py` | none - empty file
`src/agent_runner/queries/common.py` | CT-38, CT-41
`src/agent_runner/queries/analysis_api.py` | CT-41
`src/agent_runner/queries/consumers.py` | CT-39
`src/agent_runner/queries/device_api.py` | CT-38, CT-41
`src/agent_runner/queries/query_tools.py` | none - registry list only
`src/agent_runner/queries/rights.py` | CT-38
`src/agent_runner/queries/projection.py` | CT-39
`src/agent_runner/queries/tools/__init__.py` | none - docstring only
`src/agent_runner/queries/tools/get_metrics.py` | CT-38, CT-41
`src/agent_runner/queries/tools/get_usage.py` | CT-38, CT-41
`src/agent_runner/queries/tools/get_operation.py` | CT-42
`src/agent_runner/queries/tools/list_tasks.py` | CT-38, CT-41
`src/agent_runner/queries/tools/list_workgroup_operations.py` | CT-38, CT-41
`src/agent_runner/queries/tools/get_whiteboard.py` | CT-38, CT-39
`src/agent_runner/queries/tools/get_context.py` | CT-43
`src/agent_runner/queries/tools/list_audit.py` | CT-38, CT-41
`src/agent_runner/queries/tools/get_task_messages.py` | CT-38, CT-39
`src/agent_runner/queries/tools/list_members.py` | CT-40
`src/agent_runner/queries/tools/get_task.py` | CT-38, CT-41
`src/agent_runner/queries/tools/list_workgroups.py` | CT-40
`src/agent_runner/queries/tools/list_operations.py` | CT-42

## Items

### CT-01  When a checkpoint becomes due (triggers and period)
- where: `src/agent_runner/contexts/session_state.py` `observe` (31); `src/agent_runner/contexts/store.py` `mark_due` (103), `mark_periodic` (128); `src/agent_runner/contexts/checkpoint.py` `Checkpointer.round` (794); `src/agent_runner/contexts/env.py` `ContextEnv.interval_s` (49)
- names: `agent_runner.contexts.session_state:CHECKPOINT_STATES`, `agent_runner.contexts.session_state:observe`, `agent_runner.contexts.store:mark_due`, `agent_runner.contexts.store:mark_periodic`,
  `agent_runner.contexts.store:mark_ended`, `agent_runner.contexts.final_archive:ENDS`, `agent_runner.contexts.store:_NOT_ORCHESTRATOR`, `agent_runner.contexts.store:_SETTLED`, `agent_runner.contexts.env:ContextEnv.interval_s`, `agent_runner.config:context_interval_seconds`
- kind: schedule, threshold, local-state
- decides: which session states make a checkpoint due, that a working session is saved every `CONTEXT_INTERVAL_SECONDS` (default 600) of work, counted from the `prompt_accepted` that opens a turn (`store.turn_ended`, `store.working_since`), and that an orchestrator session or an "impossible" session is never due.
  Every mark is a numbered request (`due_seq`): a take reads it again right before its export (`store.current`), so a request marked until then is coalesced, and a take or drop clears only the request it read, so the end of a turn marked during a periodic export stays due and is taken next.
  Since #5835 (ADR-5806 step 4) a subagent's session is due once, at its end: when its guest reports `stopped` or `failed`, or when the runner finds an end no guest reported (`store.mark_ended`).
- inputs: guest `session.state` records, local session rows, the setting `AGENT_RUNNER_CONTEXT_INTERVAL_SECONDS`, local `runner.context_session` and `runner.orchestrator`.
- hub knows today: the outcome only (a committed object and its audit `session.context_saved`, `src/agent_hub/contexts/store.py`); not the period and not that a checkpoint was due.
- two devices differ: with different periods the work lost at a device failure differs per device (10 minutes on one, any other value on another).
- verdict: moves
- why: the hub should send the period and the trigger states with the desired state (or order each checkpoint); the device only takes the export.
- adr538: none
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.context.interval_s`; `CONTEXT_INTERVAL_SECONDS` is not read.

### CT-02  Export and worker concurrency, loop poll
- where: `src/agent_runner/contexts/checkpoint.py` `Checkpointer.take_all` (617); `src/agent_runner/contexts/offload.py` `pool` (127); `src/agent_runner/contexts/tasks.py` `loop` (52); `src/agent_runner/contexts/store.py` `due` (160)
- names: `agent_runner.contexts.checkpoint:EXPORTS_AT_ONCE`, `agent_runner.contexts.offload:WORKERS`, `agent_runner.contexts.tasks:POLL_S`, `agent_runner.contexts.store:due`
- kind: schedule, threshold
- decides: at most 4 exports and 2 archive walks at once, 16 due checkpoints per pass oldest first, a pass every 15 s.
- inputs: fixed constants; due rows.
- hub knows today: nothing.
- two devices differ: only speed; no different outcome.
- verdict: stays
- why: protects the device's own event loop and CPU (HOT-40); own processes.
- adr538: none
- risk: low

### CT-03  Size limits of a checkpoint (workspace, transcript, entries)
- where: `src/agent_runner/contexts/checkpoint.py` `Checkpointer._export` (496), `_checkpoint` (298); `src/agent_runner/contexts/restore.py` `Restorer._limits` (906); `src/agent_runner/contexts/archive.py` `limits_for` (183)
- names: `agent_runner.contexts.env:ContextEnv.workspace_bytes`, `agent_runner.contexts.env:ContextEnv.transcript_bytes`, `agent_runner.config:context_workspace_mib`, `agent_runner.config:context_transcript_mib`, `agent_runner.contexts.archive:MAX_ENTRIES`, `agent_runner.contexts.archive:limits_for`, `agent_runner.contexts.archive:archive_bytes`
- kind: threshold, local-state, admit
- decides: up to which transcript size a session can be saved at all (else `impossible`) and which archive a restore accepts.
  No workspace is saved at any size since the ADR-072 addendum of 2026-12-12: the workspace limit only bounds the export of an older guest, which `strip` removes, and decides whether its unsaved files are counted (within it) or not (`omitted_too_large`, `git_unsaved` uncounted); until then it decided up to which size a workspace was saved.
- inputs: `AGENT_RUNNER_CONTEXT_WORKSPACE_MIB`, `AGENT_RUNNER_CONTEXT_TRANSCRIPT_MIB` (both default 4096), the constant 200 000 entries.
- hub knows today: nothing of the limits; it has its own quota at upload (`quota_exceeded`, `size_exceeded` in `src/agent_hub/contexts/store.py`).
- two devices differ: a checkpoint taken on a device with larger limits is refused on a device with smaller ones (`size_exceeded` becomes `context_invalid`), so the session starts without its state.
- verdict: moves
- why: the hub should send one set of limits (platform or workgroup) with the desired state; the device passes them to the guest.
- adr538: none
- risk: high
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.context.workspace_mib` and `decisions.context.transcript_mib`; the two settings are not read.

### CT-04  Export retry schedule and giving up
- where: `src/agent_runner/contexts/checkpoint.py` `retry_delay` (160), `Checkpointer._postpone` (599), `_take_safely` (608); `src/agent_runner/contexts/store.py` `postpone` (342)
- names: `agent_runner.contexts.checkpoint:MAX_ATTEMPTS`, `agent_runner.contexts.checkpoint:BACKOFF_BASE_S`, `agent_runner.contexts.checkpoint:BACKOFF_CAP_S`, `agent_runner.contexts.checkpoint:retry_delay`, `agent_runner.contexts.checkpoint:RETRY_REFUSALS`, `agent_runner.contexts.checkpoint:Checkpointer._postpone`, `agent_runner.contexts.final_archive:takes`
- kind: retry-policy, threshold
- decides: that a failed export is retried 5 s doubling to 1 h and dropped for good after 8 attempts.
  Since #5835 the request of an ended subagent waits without using up an attempt while the hub's answer whether it takes the archive is missing (`decision_missing`).
- inputs: guest errors, a missing workgroup key, local attempt count.
- hub knows today: nothing (only that no new checkpoint arrives).
- two devices differ: versions with other counts give up earlier or later; a dropped request means a session without a checkpoint.
- verdict: moves
- why: retrying its own guest may stay a mechanic, but giving up is a decision: the device should report each failed attempt and the hub decides when a checkpoint counts as missing.
- adr538: none
- risk: medium

### CT-05  Checkpoint ledger: drop outcomes and whether a VM may be replaced
- where: `src/agent_runner/contexts/checkpoint.py` `_ended` (208), `Checkpointer._drop` (584), `flush_vm` (629), `vm_pending` (640); `src/agent_runner/contexts/store.py` `drop_due` (243), `checkpoint_holds` (282), `_hold` (308), `fallback_times` (324); `src/agent_runner/contexts/vm_retire.py` `RETIRE_HOOKS` (50)
- names: `agent_runner.contexts.checkpoint:NOTHING_REFUSALS`, `agent_runner.contexts.checkpoint:NOTHING_ARCHIVES`, `agent_runner.contexts.checkpoint:IMPOSSIBLE_REFUSALS`, `agent_runner.contexts.checkpoint:_ended`, `agent_runner.contexts.store:drop_due`, `agent_runner.contexts.store:DROP_OUTCOMES`, `agent_runner.contexts.store:COMPLETE_STATES`, `agent_runner.contexts.store:checkpoint_holds`,
  `agent_runner.contexts.store:_hold`, `agent_runner.contexts.store:_TURNS`, `agent_runner.contexts.store:fallback_times`, `agent_runner.contexts.checkpoint:Checkpointer.flush_vm`, `agent_runner.contexts.checkpoint:Checkpointer.vm_pending`, `agent_runner.contexts.vm_retire:pending`, `agent_runner.contexts.vm_retire:checkpoints`, `agent_runner.contexts.vm_retire:fallbacks`
- kind: admit, policy-check, local-state
- decides: whether a failed checkpoint means "nothing to save", "impossible on this VM" or "dropped", and from that whether a VM is held back from a golden switch or `vm replace` (`checkpoint_due`, `checkpoint_missing`, `workspace_incomplete`, `checkpoint_impossible`).
- inputs: guest refusal codes, local accepted-prompt count, local `runner.context_session` and `runner.context_object` rows, local failed-restore marks.
- hub knows today: the committed objects and whether one is complete (`complete_checkpoint` in `src/agent_hub/contexts/store.py`); not the device's drop outcomes or hold reasons from this area.
- two devices differ: one device replaces a VM whose session has no usable checkpoint while another holds it; the first loses the session's work.
- verdict: moves
- why: the hub should hold the checkpoint state per session (it already knows what is committed and complete) and tell the device whether a VM may go; the device reports attempts and guest refusals.
- adr538: none
- risk: high

### CT-06  Skipping an unchanged checkpoint
- where: `src/agent_runner/contexts/checkpoint.py` `Checkpointer._checkpoint` (298)
- names: `agent_runner.contexts.checkpoint:Checkpointer._checkpoint`, `agent_runner.contexts.checkpoint:Checkpointer._held`, `agent_runner.contexts.archive:Context.content_sha256`, `agent_runner.contexts.store:taken`
- kind: measure-decide, local-state
- decides: that an archive whose content hash (transcript members, and since the ADR-072 addendum of 2026-12-12 also `unsaved` of `context.json` and an older guest's `git.json`) equals the last one is not sealed and uploaded again - only when the state of that checkpoint is known (`DueSession.archive_state`, else it is taken anew); it then writes that state again.
  Since #5835 an unchanged archive of a subagent is sealed again when the copy sealed before is neither committed nor whole in the cache.
- inputs: the hash of the plaintext archive, the stored hash of the last one and the state stored with it (`context_session.archive_state`).
- hub knows today: nothing (it is blind to content).
- two devices differ: none; after a move the hash is absent and a new object is made.
- verdict: stays
- why: a dedupe on plaintext only the holder of the plaintext can do; with P7 it moves to the guest with the sealing.
- adr538: P7
- risk: low

### CT-07  Detecting a missed end of turn and asking the guest to end it
- where: `src/agent_runner/contexts/checkpoint.py` `Checkpointer._watch_turn` (437), `_missed_end` (451); `src/agent_runner/contexts/archive.py` `_line_facts` (271)
- names: `agent_runner.contexts.checkpoint:Checkpointer._watch_turn`, `agent_runner.contexts.checkpoint:Checkpointer._missed_end`, `agent_runner.contexts.checkpoint:END_TURN`, `agent_runner.contexts.env:ContextEnv.conversations`, `agent_runner.contexts.archive:Context.turn_ended`, `agent_runner.contexts.archive:Context.conversation_sha256`, `agent_runner.contexts.archive:TURN_KINDS`
- kind: measure-decide, local-state
- decides: that a `working` session whose conversation ended with a final answer and did not change between two exports is probably idle, and sends the guest the control action `end_turn`.
- inputs: the transcript content of the export, an in-memory hash per session (lost at a daemon restart), the guest's feature level.
- hub knows today: only the resulting `idle` transition.
- two devices differ: on a device with an older runner or guest such sessions stay `working` for hours with instructions waiting; on a newer one they are released.
- verdict: moves
- why: "a session is stuck" is a platform judgement; the party that reads the content (guest or central executor under P7) should report the fact and the hub should order the end of the turn.
- adr538: P7
- risk: medium

### CT-08  What a checkpoint leaves out (git-held files, rebuildable directories)
- where: `src/agent_runner/contexts/gitpart.py` `HISTORY`, `REBUILDABLE`, `_rebuildable`, `UnsavedCount`, `kept`, `strip` (since the ADR-072 addendum of 2026-12-12; `_scan`, `_decide` and `reduce` were removed); `src/agent_guest/contexts.py` `Unsaved`, `unsaved`; `src/agent_runner/contexts/checkpoint.py` `Checkpointer._checkpoint`
- names: `agent_runner.contexts.gitpart:REBUILDABLE`, `agent_runner.contexts.gitpart:HISTORY`, `agent_runner.contexts.gitpart:_rebuildable`, `agent_runner.contexts.gitpart:strip`, `agent_runner.contexts.gittree:tips`, `agent_guest.contexts:Unsaved`
- kind: policy-check, choose
- decides: which files are not stored in a checkpoint - since the ADR-072 addendum of 2026-12-12 none of the workspace (the hub stores no copies of code, rule E-67), also from an older guest's archive (`strip`), and never the agent program's file history (`HISTORY`) - and which files count as unsaved (`UnsavedCount`, the guest's `Unsaved`):
  untracked directories named `node_modules`, `.venv`, `__pycache__` and five more and the bundles of `github.bundle` do not.
  Until then: files equal to the pushed commit and those directories were left out.
- inputs: the device's record of pushed commits per repository directory (`gittree.tips`), the fixed name list, the workspace (guest) or an older guest's archive content.
- hub knows today: the restore outcome (`git`/`git_unsaved`, the number of unsaved files).
- two devices differ: a runner or guest version with another list counts other directories as unsaved; nothing of the workspace is stored on either.
- verdict: moves
- why: the list and the rule are platform policy the hub should send; with P7 the guest applies them because the runner no longer sees the archive.
- adr538: P7
- risk: medium

### CT-09  Device-local blob store and the "pending repository" fallback at restore
- where: `src/agent_runner/contexts/gitpart.py` `Blobs.evict` (230), `expand` (792), `_expand` (814), `_moved` (853); `src/agent_runner/contexts/env.py` `ContextEnv.blobs` (71)
- names: `agent_runner.contexts.gitpart:Blobs`, `agent_runner.contexts.gitpart:Blobs.evict`, `agent_runner.contexts.gitpart:expand`, `agent_runner.contexts.gitpart:PENDING`, `agent_runner.contexts.gitpart:Expanded.pending`, `agent_runner.contexts.env:ContextEnv.blobs`
- kind: fallback, local-state, threshold
- decides: that committed files left out of a checkpoint are restored only from this device's own encrypted copies, and that a repository with a missing copy is restored as "pending" (changes under `restore-pending/`, the agent must check out itself).
- inputs: the local blob directory, its size bound (`CONTEXT_CACHE_MIB`, least recently used evicted), the archive's `git.json`.
- hub knows today: only the audit `workspace: partial` afterwards.
- two devices differ: the same checkpoint restores completely on the device that took it and only partially on any other device (every move or failover).
- verdict: removed
- why: once the central executor fetches the committed files from git for the guest (the sealed `github.checkout` path of P4) and the guest reduces and expands (P7), no device-local copy and no device-dependent result is needed.
- adr538: P7
- risk: medium

### CT-10  Which epoch key an object or event is sealed with
- where: `src/agent_runner/contexts/checkpoint.py` `current_key` (165); `src/agent_runner/sync/seal.py` `StoreSealer.seal` (74)
- names: `agent_runner.contexts.checkpoint:current_key`, `agent_runner.sync.seal:StoreSealer.seal`, `agent_runner.sync.seal:check_draft`
- kind: choose, local-state
- decides: that checkpoints, logs, pull-request links and events are sealed with the highest epoch key this device holds (for events: at or above the epoch the hub refused).
- inputs: `runner.scope_key`, `runner.log_head`.
- hub knows today: the hub checks the epoch on receipt and answers `reseal` (the device reacts in `src/agent_runner/sync/push.py` `_apply`).
- two devices differ: a device whose key fetch lags seals with an older epoch; events are resealed, checkpoints and links are not.
- verdict: removed
- why: with P7 the runner drops its scope keys and seals nothing; the guest and the central executor seal.
- adr538: P7
- risk: low

### CT-11  A run or job log is dropped when the device holds no workgroup key
- where: `src/agent_runner/contexts/logs.py` `store_log` (41, 47-49)
- names: `agent_runner.contexts.logs:store_log`
- kind: fallback
- decides: that the kept output of a test run or work VM job is not stored at all when the workgroup key is missing at that moment.
- inputs: `runner.scope_key`.
- hub knows today: nothing (the operation result simply has no `log_ref`); only a local log line `log_key_missing`.
- two devices differ: the same run has a readable log on one device and none on another whose key is not there yet.
- verdict: removed
- why: with P7 the guest of the work or test VM seals the log itself (sealed logs of test runs and work VM jobs).
- adr538: P7
- risk: medium

### CT-12  Reading the hub's upload refusals (retry, expired, refused for good)
- where: `src/agent_runner/contexts/checkpoint.py` `_expired` (254), `Checkpointer.upload` (648), `Checkpointer._expired` (698), `_retry` (731), `upload_round` (738); `src/agent_runner/contexts/store.py` `uploads` (538)
- names: `agent_runner.contexts.checkpoint:UPLOAD_RETRY_CODES`, `agent_runner.contexts.checkpoint:EXPIRED_POINTERS`, `agent_runner.contexts.checkpoint:_expired`, `agent_runner.contexts.checkpoint:Checkpointer.upload`, `agent_runner.contexts.checkpoint:Checkpointer._expired`,
  `agent_runner.contexts.checkpoint:Checkpointer.upload_round`, `agent_runner.contexts.store:uploads`, `agent_runner.contexts.store:finish_object`
- kind: retry-policy, fallback
- decides: from error codes and JSON pointers whether an upload is retried, whether the hub "expired" it (then a new checkpoint is taken), or whether the object is `refused` for good and stays only on this device; 8 uploads per pass, oldest first.
  Since #5835 the checkpoints of main sessions go before the archives of subagents, and the queue is read again before each archive; an expired archive of a subagent is sealed again from the cache, since its guest may be gone.
- inputs: hub refusal code and `detail.pointers`, local `uploaded` count.
- hub knows today: the hub decides acceptance, quota and the 6 h expiry (`STALE_UPLOAD`, `expire` in `src/agent_hub/contexts/store.py`); it does not know what the device concluded.
- two devices differ: a version that reads a code differently keeps a checkpoint local-only that another would upload again; a local-only checkpoint is lost with the device.
- verdict: moves
- why: retry with backoff towards the hub stays a transport mechanic; the disposition (again, new object, final) should be an explicit answer of the hub instead of an inference from codes and pointers.
- adr538: none
- risk: medium

### CT-13  Which checkpoints the device keeps and deletes
- where: `src/agent_runner/contexts/checkpoint.py` `Checkpointer.evict` (751), `Checkpointer._held`; `src/agent_runner/contexts/final_archive.py` `release`
- names: `agent_runner.contexts.checkpoint:Checkpointer.evict`, `agent_runner.contexts.checkpoint:Checkpointer._held`, `agent_runner.contexts.final_archive:release`, `agent_runner.contexts.env:ContextEnv.cache_bytes`, `agent_runner.config:context_cache_mib`, `agent_runner.contexts.store:cache_rows`
- kind: threshold, local-state, schedule
- decides: that the newest object per task is always kept, older ones go once they are no longer uploading, and above `CONTEXT_CACHE_MIB` (default 20 480) the oldest non-newest objects go whatever their state, also ones not uploaded yet.
  Since #5835 the archive of a subagent counts per subagent, not per task: the newest one is kept until the hub holds it and goes then.
  The guest's own copy is released once the archive is sealed in the cache, after an unchanged export only while the sealed copy still exists, when the guest has nothing to export, or when the hub takes no archive of a subagent.
- inputs: local object rows, the setting.
- hub knows today: nothing; it has its own list and pins (`UNPINNED`, `newest` in `src/agent_hub/contexts/store.py`).
- two devices differ: a device with a small cache deletes checkpoints that a restore on that device would have preferred (CT-15), another keeps them.
- verdict: moves
- why: a bound that protects the disk stays, but which object may go should follow the hub's knowledge of what it holds and has pinned.
- adr538: none
- risk: medium

### CT-14  Waiting for the final checkpoint before a restore
- where: `src/agent_runner/contexts/restore.py` `Restorer.amend` (576-668), `wait_final` (709), `_settled` (726), `_wait_hub` (738)
- names: `agent_runner.contexts.restore:Restorer.wait_final`, `agent_runner.contexts.restore:Restorer._settled`, `agent_runner.contexts.restore:Restorer._wait_hub`, `agent_runner.contexts.restore:SETTLED_STATES`, `agent_runner.contexts.restore:LOCAL_STEP_S`, `agent_runner.contexts.restore:HUB_STEP_S`, `agent_runner.contexts.env:ContextEnv.wait_s`, `agent_runner.config:context_wait_seconds`,
  `agent_runner.contexts.restore:_source`
- kind: schedule, threshold, fallback
- decides: how long a starting session waits for the last checkpoint of the session it continues (default 180 s), polling the local store or `GET /v1/device/state`, and that it continues "stale" when the wait runs out; no wait after a device failure.
- inputs: `AGENT_RUNNER_CONTEXT_WAIT_SECONDS`, local source session state, the desired state's `resume_from`, `failovers`, `context`.
- hub knows today: the inputs (it names `resume_from`, `failovers` and `context`) and afterwards `stale` in the audit.
- two devices differ: with different wait times one device restores the full last state and another starts with the last steps missing.
- verdict: moves
- why: the hub sees when the source's final checkpoint is committed and should start the new session only then, naming the object; no wait and no timeout on the device.
- adr538: none
- risk: high
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.context.wait_s`; `CONTEXT_WAIT_SECONDS` is not read.

### CT-15  Choosing the checkpoint to restore
- where: `src/agent_runner/contexts/restore.py` `order_key` (466), `choose` (474), `Restorer.amend` (576-668), `candidates` (755); `src/agent_runner/contexts/store.py` `objects_of_task` (524)
- names: `agent_runner.contexts.restore:order_key`, `agent_runner.contexts.restore:choose`, `agent_runner.contexts.restore:Restorer.candidates`, `agent_runner.contexts.restore:refused_object`, `agent_runner.contexts.restore:Candidate`
- kind: choose, rank
- decides: which checkpoint a session restores: it ranks its own cached objects (also ones the hub refused or never got) against the hub's `context` (own session, then source, then by session time), and after a hub `context_refused` may still pick a local-only object.
- inputs: `runner.context_object`, the desired entry's `context` and `context_refused`.
- hub knows today: the hub decides the same thing with the same order (`newest`, `_NEWEST_FIRST` in `src/agent_hub/contexts/store.py`; `offered` in `src/agent_hub/contexts/start_failures.py`), but without the device's local-only objects.
- two devices differ: the same task continues from different checkpoints depending on which device starts it.
- verdict: moves
- why: the hub should name the object; the device reports the objects it holds that the hub does not (ID, session, time), so the hub can choose one of them.
- adr538: none
- risk: high

### CT-16  Device-local memory of failed starts from a checkpoint
- where: `src/agent_runner/contexts/store.py` `restore_failures` (417), `restore_refused` (427), `mark_restore_failed` (401); `src/agent_runner/contexts/restore.py` `Restorer.restore` (821), `observe` (1107)
- names: `agent_runner.contexts.store:RESTORE_FAILURES_MAX`, `agent_runner.contexts.store:START_FAILURES`, `agent_runner.contexts.store:restore_refused`, `agent_runner.contexts.store:mark_restore_failed`, `agent_runner.contexts.restore:observe`, `agent_runner.contexts.restore:FAILED_START_REASONS`
- kind: local-state, admit, threshold
- decides: that a checkpoint is skipped at the next start after a failed start from it and never used again after 2 such failures on this device.
- inputs: local `restore_failed` marks per task and object.
- hub knows today: the hub keeps the same rule for every device (`FAILURES_MAX = 2`, `refused`, `record` in `src/agent_hub/contexts/start_failures.py`).
- two devices differ: the local count and the hub's count diverge; a device refuses a checkpoint the hub still offers, or tries one again that failed elsewhere.
- verdict: removed
- why: the hub's rule covers it once the device only restores what the hub names (CT-15); the device reports the failed start.
- adr538: none
- risk: medium

### CT-17  Version rule for a restore
- where: `src/agent_runner/contexts/restore.py` `compatible` (484), `Restorer.restore` (821-883)
- names: `agent_runner.contexts.restore:compatible`, `agent_runner.contexts.archive:AGENT_KIND`, `agent_runner.contexts.archive:Context.max_version`, `agent_runner.contexts.archive:version_key`
- kind: policy-check
- decides: that a checkpoint is refused (`version_incompatible`, fresh start) when the VM's agent is older than the highest version written in the transcript.
- inputs: the transcript lines of the archive, the VM's agent version.
- hub knows today: the VM's `agent_version` from session transitions; not the transcript's version; the outcome as audit.
- two devices differ: a session moved to a device with an older golden loses its conversation; the hub placed it there without knowing.
- verdict: moves
- why: the transcript version should be reported as metadata with the checkpoint, so the hub checks it before it places the session and never orders an impossible restore.
- adr538: P7
- risk: medium

### CT-18  The emergency path and the sentences told to the agent
- where: `src/agent_runner/contexts/restore.py` `Restorer.fallback` (688), `restored_line` (519), `fit_note` (358), `pending_text` (299), `Restorer._where` (670)
- names: `agent_runner.contexts.restore:Restorer.fallback`, `agent_runner.contexts.restore:REASONS`, `agent_runner.contexts.restore:RESTORE_FAILED_LINE`, `agent_runner.contexts.restore:STALE_TEXT`, `agent_runner.contexts.restore:WORK_VM_TEXT`, `agent_runner.contexts.restore:restored_line`, `agent_runner.contexts.restore:fit_note`, `agent_runner.contexts.restore:NOTE_MAX`,
  `agent_runner.contexts.restore:Restorer._where`
- kind: fallback, policy-check
- decides: that on any restore failure the session starts fresh with an instruction to read the task's messages, and which sentence the agent gets about where it continues, what is missing and what was cut.
- inputs: the failure reason, the manifest's author device, local VM records, failover entry.
- hub knows today: the outcome (audits `session.context_fallback {reason}` and `session.context_restored`).
- two devices differ: runner versions tell the agent different things for the same situation; a fresh start instead of a restore is decided per device.
- verdict: moves
- why: whether a session starts fresh is a decision of the hub, and harness text is session content that the central executor hands sealed to the guest.
- adr538: P7
- risk: medium

### CT-19  Retrying hub reads during a restore
- where: `src/agent_runner/contexts/restore.py` `Restorer._hub` (923), `restore_with_retry` (784)
- names: `agent_runner.contexts.restore:FETCH_BACKOFF_S`, `agent_runner.contexts.restore:FETCH_BACKOFF_CAP_S`, `agent_runner.contexts.restore:TRANSIENT_CODES`, `agent_runner.contexts.restore:Restorer._hub`, `agent_runner.contexts.restore:Restorer.restore_with_retry`
- kind: retry-policy, fallback
- decides: that a transient hub failure is retried 1 s doubling to 15 s until the deadline of CT-14, and that a cached copy that fails its checks is fetched once more from the hub.
- inputs: hub errors, the local clock.
- hub knows today: nothing.
- two devices differ: only through the deadline of CT-14.
- verdict: stays
- why: a transport mechanic to reach the hub; its bound disappears with CT-14.
- adr538: none
- risk: low

### CT-20  Content rules applied to the guest's archive
- where: `src/agent_runner/contexts/archive.py` `_checked_place` (374), `_link_ok` (348), `inspect` (407-466)
- names: `agent_runner.contexts.archive:inspect`, `agent_runner.contexts.archive:_checked_place`, `agent_runner.contexts.archive:_link_ok`, `agent_runner.contexts.archive:parse_context`, `agent_runner.contexts.gitpart:parse_git`
- kind: policy-check
- decides: that an archive with a protected workspace name, a link leaving the workspace or a conversation without a complete turn (`context_incomplete`) is never sealed or restored.
- inputs: the plaintext archive.
- hub knows today: nothing.
- two devices differ: versions with different rules save or refuse the same workspace.
- verdict: moves
- why: the size and path checks protect the host from its VM and are legitimate today, but the runner must not read session content; ADR-538 moves these checks into the session's guest with the outcome handed to the runner as metadata.
- adr538: P7
- risk: low

### CT-21  Registering a pull-request link (created or adopted, when, fallback for an older hub)
- where: `src/agent_runner/contexts/prlinks.py` `register` (44), `_stored_adopted` (83), `_post` (110), `round` (138); `src/agent_runner/contexts/store.py` `settle_own_adoptions` (618), `pr_link_work` (643)
- names: `agent_runner.contexts.prlinks:register`, `agent_runner.contexts.prlinks:_stored_adopted`, `agent_runner.contexts.prlinks:_post`, `agent_runner.contexts.store:ADOPTED`, `agent_runner.contexts.store:OWN_CREATION`, `agent_runner.contexts.store:ADOPTED_WAIT_S`, `agent_runner.contexts.store:settle_own_adoptions`, `agent_runner.contexts.store:pr_link_work`,
  `agent_runner.contexts.checkpoint:RETRY_CODES`
- kind: policy-check, schedule, fallback, retry-policy
- decides: whether a session counts as creator or adopter of a pull request, that an adoption is registered only after `LINK_WAIT_S`, that an own re-adoption is settled without registration, and that the link is sent without its sealed body when the hub refuses the field.
- inputs: this device's `runner.operation` rows only, the workgroup key, hub answers.
- hub knows today: the hub stores the link first-come (`link_pr`, `device_pr_link` in `src/agent_hub/contexts/store.py`); it cannot see repository or number.
- two devices differ: "own creation" is judged from one device's operations; a creation on device A and an adoption on device B of the same session history are not recognised, so the creator recorded depends on timing between devices.
- verdict: moves
- why: the central executor runs `github.create_pull_request` from P4 on and knows repository, number and `existing` for every device; it should register the link.
- adr538: P4 (the operation moves; the registration itself is not named in ADR-538)
- risk: medium

### CT-22  Who took part in a pull request (role and which pull request a push belongs to)
- where: `src/agent_runner/contexts/involvement.py` `target` (92), `core_repos` (136), `register` (152), `_post` (167), `_retry` (219), `round` (229); `src/agent_runner/contexts/store.py` `involvement_work` (786), `pull_of_branch` (804), `read_before` (841)
- names: `agent_runner.contexts.involvement:NUMBERED`, `agent_runner.contexts.involvement:BRANCHED`, `agent_runner.contexts.involvement:UNMOVED`, `agent_runner.contexts.involvement:RESOLVE_WINDOW`, `agent_runner.contexts.involvement:target`, `agent_runner.contexts.involvement:register`, `agent_runner.contexts.store:pull_of_branch`, `agent_runner.contexts.store:read_before`,
  `agent_runner.contexts.store:own_creation`, `agent_runner.contexts.store:INVOLVEMENT_TYPES`
- kind: policy-check, choose, schedule, retry-policy
- decides: the role of each operation (`created`, `adopted`, `pushed`, `reviewed`, `read` once per session and outside the core repositories every one that showed a head, ...), which pull request a push or rebase of a branch belongs to (the one of the push's own time: the task's own, after 2 days another task's by the same rule), and when to give up as `skipped`.
  It also decides that a round sends nothing while the hub's list of core repositories (ADR-1137 §6) is not answered, also after a refusal or an older hub's `404`, never with a default list: one log line, and every due row takes the backoff of `_retry`.
  It adds `pull` only for a row whose operation's organization is the core organization the hub answers, never for another organization's row.
- inputs: this device's `runner.operation` rows, the local clock, the hub's core organization and its repositories (`GET /v1/device/core-repos`), the organization of each operation.
- hub knows today: the role and time it is sent (`src/agent_hub/contexts/involvement.py`); it knows every operation's type and state but not its parameters - for a core repository it gets the pull request in the clear and names the repositories itself (ADR-1137 §6).
- two devices differ: a push on one device and the pull request opened on another are never matched (skipped after 2 days), so the recorded participants depend on which devices the task ran on.
- verdict: moves
- why: the central executor executes all these operations from P4 on and sees them across devices; it should derive role and pull request.
- adr538: P4 (the operations move; the involvement report is not named in ADR-538)
- risk: medium

### CT-23  Polling the outcome of pull requests
- where: `src/agent_runner/contexts/outcomes.py` `WORK` (66), `due` (120), `_read` (142), `_links` (210), `_store_answer` (251), `round` (308); `src/agent_runner/contexts/tasks.py` `loop` (72)
- names: `agent_runner.contexts.outcomes:ROUND_S`, `agent_runner.contexts.outcomes:RECHECK`, `agent_runner.contexts.outcomes:READS_PER_ROUND`, `agent_runner.contexts.outcomes:PAGE`, `agent_runner.contexts.outcomes:WORKING`, `agent_runner.contexts.outcomes:due`, `agent_runner.contexts.outcomes:_read`, `agent_runner.contexts.outcomes:_links`, `agent_runner.contexts.outcomes:_store_answer`,
  `agent_runner.contexts.outcomes:round`
- kind: schedule, rank, admit, choose, threshold
- decides: which pull requests are read at GitHub and when (every 5 min, each at most every 15 min, 20 per round, oldest check first, never while a session of the task works here), with whose identity and whether that person may still act, and when a task's reports end.
  Since 2026-12-23 (#2262) a due pull request whose state the hub served with `served_until` is not read until that time; the hub decides it (`served_outcome`).
  Since 2026-12-24 (#2495) a pull request whose link the hub covers (switch `pr_outcomes_book`) is never read at GitHub; the hub decides its outcome (`covered_outcome`).
  Since #2610 a covered link the hub's newest assignment no longer names is read at GitHub again unless the hub named its merge; the hub's assignment decides it (`_keep_covered`).
- inputs: this device's operations and sessions, workgroup settings, the membership log, GitHub's answer, the hub's answer per task.
- hub knows today: only the reported outcome; it books the task (`agent_hub.tasks.completion`).
- two devices differ: only the device that opened a pull request reads it; while that device is off, failed or stripped, the task is never booked as done.
- verdict: moves
- why: the central executor reads the outcome with the acting person's identity and reports it, as ADR-538 section 4 states.
  Amended 2026-12-15 by rule E-88: the outcomes come from the hub's own state ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) P8; ADR-538 §4b point 6), not from the central executor.
- adr538: P4
- risk: high

### CT-24  Device-local record of what git holds, and its retention
- where: `src/agent_runner/contexts/gittree.py` `record_checkout` (98), `record_commit` (104), `record_unknown` (140), `checked_out` (92), `record_push` (148), `bases` (158), `tips` (202), `adopt_references` (229), `touch` (243), `prune` (258);
  `src/agent_runner/github/commit.py` `_record` (953); `src/agent_runner/contexts/checkpoint.py` `Checkpointer._trees` (376), `Checkpointer._readopt` (418);
  `src/agent_runner/contexts/store.py` `checkpoint_references` (232) (since the ADR-072 addendum of 2026-12-12)
- names: `agent_runner.contexts.gittree:record_checkout`, `agent_runner.contexts.gittree:record_commit`, `agent_runner.contexts.gittree:record_unknown`, `agent_runner.contexts.gittree:checked_out`,
  `agent_runner.contexts.gittree:record_push`, `agent_runner.contexts.gittree:bases`, `agent_runner.contexts.gittree:tips`, `agent_runner.contexts.gittree:adopt`, `agent_runner.contexts.gittree:adopt_references`, `agent_runner.contexts.gittree:touch`, `agent_runner.contexts.gittree:KEEP_DAYS`,
  `agent_runner.contexts.gittree:prune`, `agent_runner.contexts.checkpoint:Checkpointer._readopt`, `agent_runner.contexts.store:checkpoint_references`,
  `agent_runner.github.commit:_record`
- kind: local-state, schedule
- decides: which commit counts as the base of a repository directory (the newest pushed one this device recorded) and which unpushed commit after it a checkpoint names (`tips`, the reference a checkpoint carries instead of the workspace);
  the tree of a commit whose parent this device recorded none of is the parent's listing at GitHub with the commit's changes (`_record`, `checked_out`), else unknown (`record_unknown`), and a checkpoint naming an unknown tree counts nothing (`Checkpointer._trees`);
  and that the record of a session that ended or that the runner no longer has is deleted after 30 days untouched - never the record of a session that has not ended, however long it is idle or suspended;
  every checkpoint refreshes the rows it names (`touch`), and a session whose rows are still gone adopts the references of its newest checkpoint again (`Checkpointer._readopt`, `context_session.checkpoint_refs`).
- inputs: results of `github.checkout`, `github.commit`, `github.push` executed on this device; the references of a restored checkpoint (`adopt_references`) and of the session's newest checkpoint (`checkpoint_refs`); the session's state (`runner.session`).
- hub knows today: the references only inside the sealed checkpoint (`git.json` v2), which it cannot read.
- two devices differ: since the ADR-072 addendum of 2026-12-12 no device stores any of the workspace; a device without the record (after a move to a device that did not restore the checkpoint) names no repository and counts the workspace's files as unsaved until the session checks its repositories out again; before it, such a device stored the whole workspace (CT-08, CT-09).
- verdict: removed
- why: from P4 the central executor builds and pushes the commits and knows the trees; from P7 the guest reduces the archive.
- adr538: P4
- risk: low

### CT-25  Push pacing and the hedged second request
- where: `src/agent_runner/sync/push.py` `Pusher._rate_limit` (328), `hedge_after` (460), `_may_hedge` (468), `_post` (473), `run` (614)
- names: `agent_runner.sync.push:MAX_ITEMS`, `agent_runner.sync.push:MAX_BATCH_BYTES`, `agent_runner.sync.push:MIN_INTERVAL_S`, `agent_runner.sync.push:HEDGE_MIN_S`, `agent_runner.sync.push:HEDGE_FACTOR`, `agent_runner.sync.push:HEDGE_WINDOW`, `agent_runner.sync.push:HEDGE_SPACING_S`, `agent_runner.sync.push:HEDGE_MAX_BYTES`, `agent_runner.sync.push:IDLE_POLL_S`,
  `agent_runner.sync.push:Pusher.hedge_after`, `agent_runner.sync.push:BATCH_HEADROOM`, `agent_runner.sync.push:BATCH_LEAST`, `agent_runner.sync.push:Pusher._fit`
- kind: schedule, measure-decide, threshold
- decides: batch size (after a push the hub stored in part, four times what it stored), one push per 100 ms start to start, and that an unanswered push is sent once more after three times the median answer time of the last 16 pushes.
- inputs: fixed constants, measured answer times, the hub's `acked_through`.
- hub knows today: the hub's pacer has the matching rate as its own constant (`src/agent_hub/outbox/pacing.py`); it does not send it.
- two devices differ: a device with another interval gets `429` from the pacer; no different result.
- verdict: stays
- why: a transport mechanic to reach the hub; the rate could be sent by the hub so the two constants cannot drift (note, not required).
- adr538: none
- risk: low

### CT-26  Self-repair of the outbox numbering (items declared lost, hub position adopted)
- where: `src/agent_runner/sync/push.py` `Pusher._gap` (347), `_realign` (366), `_conflict` (391), `_conflict_reason` (421), `RECEIPT_S` (195), `_answered_asked` (611-612), `_unproven` (631-636), `_young` (638-641; these four at b725ce36); `src/agent_runner/sync/outbox.py` `realign` (482), `adopt_after_loss` (525), `rewind` (472)
- names: `agent_runner.sync.push:Pusher._gap`, `agent_runner.sync.push:Pusher._realign`, `agent_runner.sync.push:Pusher._conflict`, `agent_runner.sync.push:Pusher._conflict_reason`, `agent_runner.sync.push:LOSS_LIMIT`, `agent_runner.sync.push:Pusher.conflict_repairable`, `agent_runner.sync.push:Pusher.probe`, `agent_runner.sync.outbox:realign`, `agent_runner.sync.outbox:adopt_after_loss`,
  `agent_runner.sync.outbox:LOST_ALERT`, `agent_runner.sync.outbox:CONFLICT_ALERT`, `agent_runner.sync.push:RECEIPT_S`
- kind: fallback, threshold, local-state
- decides: after `origin_seq_gap` or `origin_seq_conflict` whether the device renumbers its items and gives pruned ones up as lost, whether a conflict is a "lost tail" after a power cut (only before the first answered push of the process, at most 500 items ahead) or real.
  Also, for a combined `runtime` item whose receipt the hub deleted before it said which item it holds: that the conflict is repaired the same way only when the item was written less than 1800 s ago (`RECEIPT_S`, half of the hour the hub keeps a receipt) and stops the push for good otherwise, and that only an item that young is asked for with its first measurement.
  The guard's list had named that age a transport time limit; it is a threshold the device chose, and no request waits for it.
- inputs: hub refusals, the hub's `last_origin_seq` (it is asked to confirm), the local outbox and the time an item was written, the device's clock, in-memory flags of this process.
- hub knows today: its own position (the input) and afterwards one audit `runner.alert`.
- two devices differ: versions with other limits repair where another stops for good (CT-27); events are given up by a rule the hub does not hold.
- verdict: moves
- why: the hub holds the authoritative stream; it should answer with the repair to perform (resume at N, renumber, items lost) and the device carries it out.
- adr538: none
- risk: medium

### CT-27  Stopping the push for good (`sync_fatal`)
- where: `src/agent_runner/sync/push.py` `Pusher._fail` (338), `_prepare` (302), `run` (625); `src/agent_runner/sync/outbox.py` `sync_fatal` (383), `clear_fatal` (388)
- names: `agent_runner.sync.push:Pusher._fail`, `agent_runner.sync.push:SyncFatal`, `agent_runner.sync.push:CONFLICT`, `agent_runner.sync.push:GAP`, `agent_runner.sync.push:CORRUPT`, `agent_runner.sync.outbox:FATAL`, `agent_runner.sync.outbox:sync_fatal`, `agent_runner.sync.outbox:clear_fatal`
- kind: admit, local-state
- decides: that the device stops sending anything to the hub (stored flag, survives restarts) until an operator clears it on the device, while its sessions keep running.
- inputs: a conflict or gap that is not repairable, a stored item that does not open.
- hub knows today: nothing directly: the sample `state: "sync_fatal"` (`src/agent_runner/metrics/outbox.py` 139) travels through the stopped outbox, so only the textfile gauge shows it; the heartbeat continues.
- two devices differ: one device silently stops reporting session events, states and usage; its tasks look stuck in the web.
- verdict: stays
- why: a last-line interlock against two devices with one identity; but it must report loudly to the hub (for example in the heartbeat) and the hub, not a local operator command, should clear it.
- adr538: none
- risk: high

### CT-28  Outbox retention and the one-time purge of terminal recordings
- where: `src/agent_runner/sync/outbox.py` `prune` (643), `purge_recordings` (588); `src/agent_runner/sync/tasks.py` `purge_recordings` (51)
- names: `agent_runner.sync.outbox:RETAIN_S`, `agent_runner.sync.outbox:PRUNE_BATCH`, `agent_runner.sync.outbox:prune`, `agent_runner.sync.outbox:RECORDING_KINDS`, `agent_runner.sync.outbox:purge_recordings`, `agent_runner.sync.tasks:purge_recordings`
- kind: schedule, threshold, policy-check
- decides: that acknowledged items are kept for 1 hour, and that unsent `session.terminal` events are deleted before the first push (rule E-46).
- inputs: the hub's acknowledged position, item age, event kind.
- hub knows today: the hub refuses such an event anyway (`kind_not_allowed`); it does not know the retention.
- two devices differ: with a shorter retention more items count as lost after a hub restore (CT-26).
- verdict: stays
- why: retention of sent items is a buffer of the device's own store; the purge part is a finished one-time cleanup that the hub's refusal already covers and can be removed.
- adr538: none
- risk: low

### CT-29  Scope queues: holding back and reordering items that cannot be sealed
- where: `src/agent_runner/sync/push.py` `Pusher._release` (245), `_hold` (269), `_walk` (280); `src/agent_runner/sync/outbox.py` `hold` (668), `release` (745), `_queue_of` (172)
- names: `agent_runner.sync.push:Pusher._release`, `agent_runner.sync.push:Pusher._hold`, `agent_runner.sync.push:WAITING_REMIND_S`, `agent_runner.sync.outbox:hold`, `agent_runner.sync.outbox:release`, `agent_runner.sync.outbox:_queue_of`
- kind: schedule, local-state
- decides: that an event without a usable key leaves the numbered stream with all later items of its scope and is appended again later, so items of other scopes overtake it.
- inputs: held scope keys, the verified log head.
- hub knows today: nothing while a queue waits (only the textfile gauges `outbox_held`).
- two devices differ: none beyond delay; order within a scope is kept.
- verdict: removed
- why: with P7 the runner seals nothing, so no item can wait for a key on the device.
- adr538: P7
- risk: low

### CT-30  Discarding events of a scope the device may read no more
- where: `src/agent_runner/sync/reconcile.py` `discardable` (42), `discard` (58), `step` (77)
- names: `agent_runner.sync.reconcile:discardable`, `agent_runner.sync.reconcile:discard`, `agent_runner.sync.reconcile:ORDER`, `agent_runner.sync.outbox:discard`
- kind: policy-check, admit
- decides: from its own copy of the membership log that unsent events of a scope are deleted for good.
- inputs: `OrgBook` (verified log), the scope queues.
- hub knows today: afterwards one audit `runner.alert outbox_discarded` with a count; the hub would refuse those events itself (`author_not_writer`).
- two devices differ: a device whose log copy is ahead deletes session output another would still deliver.
- verdict: removed
- why: goes with CT-29 once the runner no longer seals (P7).
- adr538: P7
- risk: medium

### CT-31  Lease of the work VM tools when the hub is silent
- where: `src/agent_runner/sync/lease.py` `failover_seconds` (27), `held` (35)
- names: `agent_runner.sync.lease:held`, `agent_runner.sync.lease:MAX_FAILOVER_SECONDS`
- kind: admit, measure-decide
- decides: that `workvm_exec` and `workvm_browse` are refused when the last verified hub answer is older than the failover time the hub sent.
- inputs: `HubClient.contact`, the desired state's `failover_seconds`, the wall clock.
- hub knows today: the hub owns the value (`AGENT_HUB_DEVICE_FAILOVER_SECONDS`; `src/agent_hub/device/state.py`, `src/agent_hub/failover/sweep.py`) and may omit it.
- two devices differ: with the local default a cut-off device goes on acting outside for sessions the hub already moved (hub time shorter than 300 s), or stops too early.
- verdict: stays
- why: only the device can stop itself when it cannot reach the hub (a safety interlock that refuses loudly); `MAX_FAILOVER_SECONDS` only checks the form of the hub's value.
  The local default was split off as RV-01 by Review 2.
- adr538: none
- risk: medium

### CT-32  Capabilities announced from local settings
- where: `src/agent_runner/sync/ws.py` `features` (112), `FEATURES` (61)
- names: `agent_runner.sync.ws:FEATURES`, `agent_runner.sync.ws:features`, `agent_runner.sync.ws:DEVICE_FLOW`, `agent_runner.sync.ws:OAUTH_APP`, `agent_runner.sync.ws:OPERATOR_GITHUB`
- kind: local-state
- decides: which GitHub connect ways the web offers for this device, from whether `github_oauth_client_id`, `github_client_id` and `operator_github_token_file` are set locally.
- inputs: device settings.
- hub knows today: the announced list; the hub gates features of the organization on it.
- two devices differ: users see different ways to connect GitHub depending on the device that serves them.
- verdict: removed
- why: these settings are refused on a platform device after the strip and the connect runs on the central executor; the fixed `FEATURES` list is version reporting and stays.
- adr538: P4 (functions), P6 (settings refused)
- risk: medium

### CT-33  Size and limits of the device's own database
- where: `src/agent_runner/store/pool.py` `store_size` (418), `session_connections` (407), `read_connections` (413), `open_store` (444), `StorePool.putconn` (355); `src/agent_runner/store/cluster.py` `ensure_connections` (429), `ensure_files` (466), `ensure_durable` (410)
- names: `agent_runner.store.pool:store_size`, `agent_runner.store.pool:session_connections`, `agent_runner.store.pool:SESSION_CONNECTIONS`, `agent_runner.store.pool:MIB_PER_SESSION_CONNECTION`, `agent_runner.store.pool:READ_SHARE`, `agent_runner.store.pool:WRITE_WAIT_S`, `agent_runner.store.pool:READ_WAIT_S`, `agent_runner.store.pool:LARGE_MESSAGE_BYTES`, `agent_runner.config:store_connections`,
  `agent_runner.store.cluster:FILES_PER_BACKEND`, `agent_runner.store.cluster:durable_wal_sync_method`
- kind: measure-decide, threshold, local-state
- decides: the number of database connections from the host's memory (or `STORE_CONNECTIONS`), the read lane's share, how long a request waits, when a connection is retired, and the cluster's durability and file limits.
- inputs: host memory, the setting, the server's `max_connections`.
- hub knows today: nothing.
- two devices differ: only capacity of the device itself.
- verdict: stays
- why: the device's own processes and hardware.
- adr538: none
- risk: low

### CT-34  The memory light of a VM (ok / tight / full) and its alarms
- where: `src/agent_runner/metrics/memory.py` `reserve_mib` (148), `judge` (159), `OomTracker.recent` (189), `Watch.judge` (215); `src/agent_runner/metrics/sampler.py` `Sampler._vm_entry` (147); `src/agent_runner/metrics/workvm.py` `entries` (187)
- names: `agent_runner.metrics.memory:VM_FREE_FRACTION`, `agent_runner.metrics.memory:TIGHT_FACTOR`, `agent_runner.metrics.memory:OOM_WINDOW_S`, `agent_runner.metrics.memory:reserve_mib`, `agent_runner.metrics.memory:judge`, `agent_runner.metrics.memory:OomTracker`, `agent_runner.metrics.memory:Watch`
- kind: measure-decide, threshold, local-state
- decides: the reserve of a VM (10 % of its RAM), and from it whether the VM is `ok`, `tight` or `full` with the alarms `reserve`, `pressure`, `oom`; "recent" OOM is kept in memory for 15 minutes.
- inputs: the guest's memory values, an in-memory OOM baseline per VM (lost at a daemon restart).
- hub knows today: the raw values and the judged `mem_state`, `mem_alarms`, `mem_reserve_bytes` as sent (`src/agent_hub/telemetry/store.py`, `src/agent_hub/platform/fleet.py`); it does not judge itself.
- two devices differ: two runner versions show different lights for the same numbers; the same `reserve_mib` is what the placement keeps free (`vm.room.judge`, outside this group), so placement differs too.
- verdict: moves
- why: the device reports the raw values (it already does) and the hub judges with one rule and sends the reserve the placement uses.
- adr538: none
- risk: medium

### CT-35  The minimum free disk of a VM and its alarm
- where: `src/agent_runner/metrics/vmdisk.py` `judge` (38), `Watch.judge` (52); `src/agent_runner/metrics/sampler.py` `Sampler._vm_entry` (150)
- names: `agent_runner.metrics.vmdisk:judge`, `agent_runner.metrics.vmdisk:Watch`, `agent_runner.config:vm_disk_free_min_mib`
- kind: threshold, local-state, measure-decide
- decides: below which free disk a workgroup VM counts as "low" (alert `vm_disk_low`); the same setting makes the placement pass the VM over.
- inputs: the guest's disk values, the setting `AGENT_RUNNER_VM_DISK_FREE_MIN_MIB`.
- hub knows today: nothing of the minimum or the judgement (they go only to the textfile); the VM sample carries the host's disk file blocks, not the guest's free disk.
- two devices differ: devices with different minima take or refuse sessions on equally full VMs; too low a value repeats the failed starts of 2026-12-03.
- verdict: moves
- why: the hub should send the minimum and receive the guest's free disk; the device applies the sent value.
- adr538: none
- risk: medium

### CT-36  Holding back and dropping metric samples
- where: `src/agent_runner/metrics/outbox.py` `OutboxSink.offer` (195)
- names: `agent_runner.metrics.outbox:MAX_AGE_S`, `agent_runner.metrics.outbox:BACKLOG_LIMIT`, `agent_runner.metrics.outbox:MOVE_SAMPLES`, `agent_runner.metrics.outbox:HELD_SAMPLES`, `agent_runner.metrics.outbox:MOVE_ROWS`, `agent_runner.metrics.outbox:MAX_SAMPLES`, `agent_runner.metrics.outbox:OutboxSink.offer`
- kind: admit, threshold, schedule
- decides: that samples wait while the WebSocket is closed or the outbox backlog is 1000 or more (other items go first), and that samples older than 48 h are deleted.
- inputs: connection state, outbox backlog, sample age.
- hub knows today: nothing; the count of dropped samples is only in the textfile.
- two devices differ: none beyond gaps in monitoring series.
- verdict: stays
- why: a buffer bound of the device's own store; the dropped count should also reach the hub.
- adr538: none
- risk: low

### CT-37  The sampler scans operator subscriptions and exports credential figures
- where: `src/agent_runner/metrics/sampler.py` `Sampler.tick`; `src/agent_runner/metrics/textfile.py` `_unmeasurable`, `_device`; `src/agent_runner/metrics/counters.py` `_operator_connects`
- names: `agent_runner.metrics.textfile:_unmeasurable`, `agent_runner.metrics.counters:_operator_connects`, `agent_runner.metrics.counters:_operator_failures`
- kind: local-state, schedule
- decides: every 15 s to export the platform key's spend, unmeasurable subscriptions and operator GitHub connects from this device (until 2026-12-27 it also scanned the operator's token directory).
- inputs: the device's quota and spend state.
- hub knows today: these go to the textfile only.
- two devices differ: figures exist per device that holds the files.
- verdict: removed
- why: subscriptions, quota, spend and the operator's GitHub account leave the runner; the central executor measures and exports them.
- adr538: P2, P3 (functions), P6 (removal)
- risk: low

### CT-38  The read scope of a session, decided on the device
- where: `src/agent_runner/queries/rights.py` `decide` (109), `ReadScope.outside_reach` (148), `require_org` (155), `readable` (178), `read_scope` (195); `src/agent_runner/queries/common.py` `workgroup` (57), `known_task` (104); `src/agent_runner/queries/device_api.py` `task` (207-223)
- names: `agent_runner.queries.rights:read_scope`, `agent_runner.queries.rights:decide`, `agent_runner.queries.rights:ReadScope.readable`, `agent_runner.queries.rights:ReadScope.require_org`, `agent_runner.queries.rights:ReadScope.require_workgroup`, `agent_runner.queries.rights:ReadScope.outside_reach`, `agent_runner.queries.rights:FiguresOnly`, `agent_runner.queries.rights:NotServed`,
  `agent_runner.queries.rights:ANALYSIS_PROFILE`, `agent_runner.queries.common:workgroup`, `agent_runner.queries.common:known_task`
- kind: policy-check, admit
- decides: for every platform read whether the session may read the organization level, its own or another workgroup, or a task: owner and instructing person must both have access, the profile's reach and the "figures only" rule of an analysis apply, and the device must serve the workgroup.
- inputs: the device's verified copy of the membership log at the moment of the call, the support roster, the session's owner, the instructing person, the session's profile.
- hub knows today: the hub checks only that the device is assigned to the workgroup (right `device:wg`, `src/agent_hub/device/access.py`, `src/agent_hub/device/routes.py`) and gets the outcome as audit `read.session.<tool>`; it does not evaluate owner, instructing person or profile for a session read.
- two devices differ: devices at different log heads or runner versions answer the same read differently: one grants what the other refuses (a rights difference).
- verdict: moves
- why: the read tools are answered centrally (ADR-538 P7: the central executor answers the platform read tools under the session key) with the hub's rights rule; the device only forwards the call.
- adr538: P7
- risk: high

### CT-39  The device's own projection of chat and whiteboards
- where: `src/agent_runner/queries/consumers.py` `keep_read_event` (22); `src/agent_runner/queries/projection.py` `keepable` (93), `messages` (170), `_replay` (224), `_first_with_id` (238), `entries` (251)
- names: `agent_runner.queries.consumers:keep_read_event`, `agent_runner.queries.projection:KINDS`, `agent_runner.queries.projection:keepable`, `agent_runner.queries.projection:messages`, `agent_runner.queries.projection:_replay`, `agent_runner.queries.projection:_first_with_id`, `agent_runner.queries.projection:entries`, `agent_runner.queries.projection:device_label`,
  `agent_runner.queries.projection:BUDGET`, `agent_runner.queries.projection:MAX_ENTRIES`, `agent_runner.queries.projection:MAX_ENTRY_TEXT`, `agent_runner.queries.projection:MAX_MESSAGE_TEXT`
- kind: local-state, policy-check, threshold
- decides: what a session sees as a task's chat and as a whiteboard: replayed from the events this device happened to receive and can open, with its own rules for which entry wins, withdrawn prompts, cuts at 768 KiB, 1000 entries and text lengths.
- inputs: `runner.read_event` (only what the device's inbox delivered while it was assigned), held epoch keys, `runner.prompt_withdrawal`.
- hub knows today: the hub has its own projection of the same events (`agent_hub.whiteboards.projection`) but cannot open the text.
- two devices differ: a device assigned later, offline for a while or without an old epoch key returns fewer messages or entries for the same task than another device; no retention of `runner.read_event` was found in this group, so its lifetime is unclear.
- verdict: moves
- why: the central executor answers these reads from the full event stream under the session key; no device-local view.
- adr538: P7
- risk: high

### CT-40  Member and workgroup lists derived from the device's log copy
- where: `src/agent_runner/queries/tools/list_members.py` `list_members` (42-87), `within_budget` (28); `src/agent_runner/queries/tools/list_workgroups.py` `my_access` (22), `list_workgroups` (30)
- names: `agent_runner.queries.tools.list_members:list_members`, `agent_runner.queries.tools.list_members:within_budget`, `agent_runner.queries.tools.list_workgroups:list_workgroups`, `agent_runner.queries.tools.list_workgroups:my_access`
- kind: policy-check, threshold
- decides: who is listed as member (agents, decertified devices and inherited admin read left out), which workgroups are listed (archived left out) with which access, in which order, and where the list is cut without paging.
- inputs: the device's verified log state, kept profile events.
- hub knows today: the hub has the same log and its own member views; not what the device answered beyond a count.
- two devices differ: lists differ with the log head and with the profile events each device holds (names shown as IDs on one device).
- verdict: moves
- why: answered centrally with the other read tools.
- adr538: P7
- risk: medium

### CT-41  Limits and filters the device applies to hub answers for a session
- where: `src/agent_runner/queries/analysis_api.py` `period` (174), `checked` (238), `audit_row` (299), `_page` (317), `_groups` (326), `_fetch` (333); `src/agent_runner/queries/device_api.py` `task_row` (98), `tasks` (140), `_session` (177), `_operation` (194)
- names: `agent_runner.queries.analysis_api:MAX_DAYS`, `agent_runner.queries.analysis_api:MAX_POINTS`, `agent_runner.queries.analysis_api:MAX_GROUPS`, `agent_runner.queries.analysis_api:MAX_LIMIT`, `agent_runner.queries.analysis_api:DEFAULT_LIMIT`, `agent_runner.queries.analysis_api:ACTION_RE`, `agent_runner.queries.analysis_api:TOKEN_RE`, `agent_runner.queries.analysis_api:MAX_DETAIL_KEYS`,
  `agent_runner.queries.analysis_api:audit_row`, `agent_runner.queries.analysis_api:checked`, `agent_runner.queries.analysis_api:_fetch`, `agent_runner.queries.device_api:task_row`, `agent_runner.queries.device_api:MAX_SESSIONS`, `agent_runner.queries.device_api:MAX_OPERATIONS`, `agent_runner.queries.tools.list_operations:ERROR_CODES`
- kind: policy-check, threshold, fallback
- decides: the longest period (92 days), most points and groups, which audit rows and detail values reach the model ("no free text through the audit"), that unknown error codes and model IDs become null, and that a hub `403`/`404` is shown as an empty list.
- inputs: tool arguments, the hub's answers, lists copied into the runner.
- hub knows today: the hub applies its own limits on the same routes (`src/agent_hub/analysis/reads.py`, `src/agent_hub/analysis/routes.py`); not the device's filtering.
- two devices differ: runner versions with other copied lists null or drop different rows; the same read shows different data.
- verdict: moves
- why: the checks that keep the hub from widening a read are a zero-trust protection today, but the business rules (what an agent may see of the audit, limits) belong to the party that answers the read centrally.
- adr538: P7
- risk: medium

### CT-42  Operation reads answered from this device's operations only
- where: `src/agent_runner/queries/tools/list_operations.py` `list_operations` (64-91); `src/agent_runner/queries/tools/get_operation.py` `get_operation` (33-36)
- names: `agent_runner.queries.tools.list_operations:list_operations`, `agent_runner.queries.tools.get_operation:get_operation`, `agent_runner.queries.tools.get_operation:MAX_WAIT_S`
- kind: local-state
- decides: that `list_operations` knows only operations this device registered, so one registered on another device is absent, and how long `get_operation` waits at most.
  Since ADR-4685 (#4917) `get_operation` asks the hub for an operation of the own task this device does not know, and for the end of one it holds as running.
- inputs: `runner.operation`.
- hub knows today: every operation of the task (`GET /v1/device/tasks/{task}`, `src/agent_hub/device/tasks.py`), without its creation time.
- two devices differ: after a task moved, the agent cannot find its earlier operations on the new device.
- verdict: moves
- why: the hub's list should be the answer (it needs the creation time in the task detail, as the module's docstring already says); waiting for a running operation of this device stays a mechanic.
- adr538: P7
- risk: medium

### CT-43  Agent name, handles and limits composed on the device
- where: `src/agent_runner/queries/tools/get_context.py` `agent_fields` (43), `get_context` (79-123)
- names: `agent_runner.queries.tools.get_context:agent_fields`, `agent_runner.queries.tools.get_context:get_context`, `agent_runner.queries.tools.get_context:MAX_CHILDREN`
- kind: fallback, policy-check
- decides: the agent's name (an automatic name computed from the title when the device holds no `task.agent_name` event), handles from the hub's number and paths, names shown as IDs without the organization level, and limits adapted to the guest's version.
- inputs: the hub's task detail, kept events, the guest's feature level.
- hub knows today: the number and paths (it sends them); not the composed answer.
- two devices differ: a device without the name event shows the automatic name, another the given one.
- verdict: moves
- why: answered centrally with the other read tools; adapting an answer to its own guest's contract version stays with the device.
- adr538: P7
- risk: low

### CT-44  When the instruction of a merge obligation is handed to a session
- where: `src/agent_runner/contexts/obligations.py` `ACTIVE` (54), `_waits` (228-239), `_vm` (242-259), `notify` (262-290)
- names: `agent_runner.contexts.obligations:ACTIVE`, `agent_runner.contexts.obligations:_waits`, `agent_runner.contexts.obligations:_vm`, `agent_runner.contexts.obligations:notify`
- kind: admit, schedule, local-state
- decides: when the instruction of a merge obligation the hub orders is handed to the session: only while the session is `idle` or `suspended` (resumed for it, a VM start), never while a credit or model pause holds it, after any person's waiting or coming prompt (`HOLD_S`), never waiting for the deliverer's lock; otherwise a later round hands it while the hub still orders it.
- inputs: the session's state on this device, its prompt queue, the deliverer's lock and wish, the pause state.
- hub knows today: the obligation, the session it names and whether the instruction reached it (`instructed`); not why a round did not hand it.
- two devices differ: versions differ in when a session is woken for the instruction.
- verdict: moves
- why: at the base 647f014 these were the branch keeper's hand-over (`keeper._vm`, `keeper.notify`; GA-39, GA-42); ADR-1316 P9a (#1965) removed the keeper and kept only this hand-over for the obligation's instruction.
  The hub should order "hand this instruction to this session now" (as GB-47 for a conflict); checking that the session's VM runs and delivering stay on the device.
- adr538: none (the timing of a notice, as GB-47)
- risk: medium

## Notes

- **Three clusters cover most of the group.** (a) Checkpoint and restore (CT-01, 03, 04, 05, 12 to 18) form one work package: the hub needs a checkpoint ledger per session (due, attempts, committed, complete, pinned, failed starts) and should send period, limits and the object to restore.
  CT-14, CT-15 and CT-16 must be done together; CT-16 disappears once CT-15 is done. (b) Pull requests (CT-21, 22, 23, 24) all depend on ADR-538 P4, but only CT-23 is named there; CT-21 and CT-22 need to be added to P4's scope. (c) Session reads (CT-38 to CT-43) are P7's "platform read tools answered by the central executor"; CT-38 and CT-39 are the high-risk ones and could be pulled forward.
- **Hub code that already decides the same thing:** `src/agent_hub/contexts/store.py` (`newest`, `_NEWEST_FIRST`, `complete_checkpoint`, `STALE_UPLOAD`, `expire`) for CT-05, 12, 13, 15; `src/agent_hub/contexts/start_failures.py` (`FAILURES_MAX`, `refused`, `offered`) for CT-16; `src/agent_hub/outbox/pacing.py` for CT-25;
  `src/agent_hub/sessions/derive.py` (`resync_step`) for the resync in `sync/resync.py`; `src/agent_hub/device/state.py` and `failover/sweep.py` for CT-31.
- **Decisions that never reach the hub at all:** CT-27 (`sync_fatal`) reports its state through the very channel it stops; CT-11 (`log_key_missing`), CT-35 (disk minimum and judgement) and CT-36 (dropped samples) are visible only in the device log or textfile.
  These need a reporting path before or with the move.
- **Device settings in this group that change behaviour across devices:** `CONTEXT_INTERVAL_SECONDS` (CT-01), `CONTEXT_WORKSPACE_MIB` and `CONTEXT_TRANSCRIPT_MIB` (CT-03), `CONTEXT_CACHE_MIB` (CT-09, CT-13), `CONTEXT_WAIT_SECONDS` (CT-14), `VM_DISK_FREE_MIN_MIB` (CT-35), `STORE_CONNECTIONS` (CT-33, stays), `TEXTFILE_DIR` (sink only, no decision),
  and the GitHub and operator settings read in `ws.features` (CT-32).
- **Dependencies on other groups:** `reserve_mib` (CT-34) and `vm_disk_free_min_mib` (CT-35) are the values the placement uses in `vm.room.judge`; `checkpoint_holds` (CT-05) feeds `vm.golden_switch`; the instructing person of a read (CT-38) is captured in `credentials.acting`; `guest_features.code_for`/`answer_for` adapt answers to the guest's version.
  The items here cover only the part inside this group.
- **Kept as "stays" on purpose, without an item:** signature and manifest verification (`sync/http.py` `verify_answer` with `TIME_WINDOW_S` and the pinned hub key, `restore.py` `fetch_verified`, `_author_key`) are zero-trust checks that protect the device from the hub;
  reconnect backoff, the heartbeat every 15 s, the hint buffer of 256 with its overflow to one `reconcile`, the connect order reconcile, push, pull, the LISTEN wake and the stale-connection resend are transport; `sync/resync.py` re-sends the session's own current state after a refusal; `store/tasks.py`, `metrics/loopwatch.py` and the pool sizing watch the device's own processes;
  `metrics/vm.py` `GUEST_TIMEOUT_S` (2 s) and `metrics/session.py` `RETENTION_S` bound a measurement.
- **CT-28 holds two parts under one verdict:** the retention stays; the one-time purge of recordings can be removed.
- **Not verified:** the hub files were read only by their function and constant names, not line by line, so "hub knows today" names the file where the matching rule lives but not its exact behaviour.
  Nothing was executed.

Since WP-00 (2026-12-21, #1966) the settings of `config.MOVED_TO_HUB` named in this group are the hub's `decisions` (`hub.device_decision`, ADR-820); the device reads none of them.
