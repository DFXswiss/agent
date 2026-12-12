# HOT-59 – decisions

Package: urgent fix.
On a runner device with slot accounts the daemon task `workvm` failed again and again from
2026-12-01 23:12 UTC (`task_failed name=workvm error=OSError`, from 23:30 `error=PermissionError`), reached the restart
limit at 23:36, and the daemon closed its pool without ending its process (`psycopg_pool.PoolClosed`): the service
manager never restarted it and the whole runner stood still until a person restarted it.

## Findings

1. **Direct file access in a slot home.**
   `limactl delete -f` refuses an instance directory without `lima.yaml`
   ("it was NOT deleted, in case it is currently being cloned into", Lima 2.3.0 `cmd/limactl/delete.go`), and
   `Lima._remove_partial` then removed the directory itself.
   The directory of a work VM belongs to a slot account
   (0700); the runner account may not read it, so `(directory / "lima.yaml").exists()` raised `PermissionError`.
   The
   passes caught only `LimaError`, so the error ended the task.
2. **Every task restart reconciled again.**
   `run_workvm` ran `left_over()` and `reconcile(left)` at every start of the
   task, also at each restart after a failure.
   Each restart therefore took the `starting` rows of the work VMs that
   sessions were starting at that moment for starts the restart of the daemon had cut off and deleted them
   (`_adopt` keeps only `running`, `stopped` and `stopping`).
   The task failed and restarted after 1, 2, 4, 8 ... s, so a
   start that began shortly before a restart was deleted about 10 s after it began: once at 23:28:43 (the task was in
   its failure loop since 23:12) and twice at 23:38:59 (the task failed right after the daemon's restart at 23:38:49
   and restarted).
   The deletion (`limactl delete -f`) ran while that start cloned or booted the instance: it removed
   `lima.yaml` while the host agent of the starting instance still wrote `ha.stderr.log` and `boot-session.tmp`, the
   removal of the directory failed, and a `Broken` instance with the 2.6 GiB `disk` stayed.
   The start itself then
   failed, and its own clean-up (`_remove`, `delete -f`) met the same `Broken` instance - and the same
   `PermissionError`.
   The leftovers fed finding 1 again at the next reconciliation and sweep.
3. **No place in the log.**
   The supervisor logged only the type name of the exception.
4. **A process that did not end.**
   After the restart limit the supervisor returned exit 1 and the pool was closed,
   but tasks outside the supervisor (implicit starts, captures) and threads of `asyncio.to_thread` in `limactl` calls
   kept the process alive and used the closed pool.

## Decisions

- **Removal through the slot's own way.**
  The root-owned wrapper (`accounts.wrapper_script`) that runs `limactl` as
  the slot account also removes the leftover of an interrupted clone in that account's own Lima home
  (`--agent-remove-partial NAME`): only a name of Lima's rule, only a real directory directly in `$LIMA_HOME`, never
  one with a `lima.yaml`, never through a symbolic link; it answers `removed` or `absent`.
  `SlotCommand.lima(slot)`
  gives `Lima` that remover (`partial_remover`); in self mode the runner owns the directory and removes it itself
  (`lima.remove_own_partial`).
  The sudoers rule is unchanged (it already allows the wrapper with any arguments as a
  slot account); the new wrapper comes with the next `agent-runner workvm install` of the update.
  An older wrapper
  passes the word to `limactl`, which refuses it: the deletion fails with `lima_failed` and is retried, the task goes
  on.
  `Lima._remove_partial` turns every `OSError` of a remover into `lima_failed` (the error's name, never the path).
- **No single failure ends a pass or the task.**
  `reconcile`, `sweep`, `slot_pass`, `idle_pass`, `pool_pass`,
  `guard_pass` and `health_pass` catch a failure per VM, pool entry and instance (`runner.workvm step_failed step=
  ... error= at=`), `run_workvm` and `run_workvm_health` per pass (`runner.workvm pass_failed`); `_remove` keeps the row
  `deleting` for the sweep on any failure, not only Lima's.
- **An alarm per failing pass.**
  Since the passes catch every failure, the supervisor's alarm would never see one
  that does not belong to a single VM (on 2026-12-02 `OSError` `EMFILE`, too many open files, in every listing of
  `slot_pass` and every probe of `health_pass`).
  `failplace.guarded` therefore raises `runner.alert pass_failing area=
  pass= error= errno= at=` once for the first failure of a pass - one it raised or one it caught per VM
  (`failplace.note`), also Lima's own failure when it fails on every slot of the pass - and `pass_recovered` after
  three passes in a row without one (no flapping of a pass that fails every other round or had nothing to do).
- **Orphans without a lock.**
  The orphan deletion lists the slots first and reads the names after (the pool entries
  before the rows, so an assignment between the two reads is in one of them): a start inserts its row with its random
  name before it clones, so a clone in flight is never taken for an orphan, and no start or workgroup VM admission
  waits for the listings.
- **Reconciliation once per daemon.**
  `left_over()` is taken once per `WorkVms`; the test-run and the VM
  reconciliation run once (`runs_reconciled`, `reconciled`); and the reconciliation never touches a VM this daemon
  works on (`_busy_here`: a waiter or an implicit start of it, or its lock).
  Each leftover is judged by its row as it
  is then; one whose step failed stays the leftover and is tried again in the next round, so a real leftover of the
  old daemon never stays.
  A start removes its own leftover through the remover above, so no `Broken` instance stays
  behind it.
- **The place of a failure.**
  `agent_runner.failplace.describe` names type, closed code (not the item name), errno name
  and the innermost six frames as `file:line:function` (file below the package, else its base name).
  The message is
  never logged.
  The supervisor and the work VM passes use it.
- **A task that keeps failing does not end the daemon.**
  The owner's proposal is taken: after more than 10 failures
  in 60 s of run time the supervisor raises `runner.alert task_failing name=<task>` once and keeps restarting the task
  with the 30 s backoff; after one window without failure `runner.alert task_recovered`.
  A task that runs longer than
  the 60 s window before each failure resets that count every time, so more than 20 failures within one hour of wall
  clock raise the alarm too (`failures=21 window_s=3600`); it ends after an hour without failure.
  Reasons: the tasks are
  independent (sessions, the hub link, operations and GitHub went on without `workvm`); a restart of the daemon
  cannot remove the cause of a deterministic failure (after the manual restart the task failed five times in 80 s
  again), it only cuts off the healthy tasks and every session start in flight; and the restart limit was the one
  path that left the process alive with a closed pool.
  The cost: a task broken for good costs one restart every 30 s
  and a log line; the alarm line names it.
  HOT-51 (silent failures) can read `task_failing` as one more signal; no
  separate detector is built here.
- **The process always ends once it decided to, within the 10 s of SIGTERM.**
  The supervisor gets 7 s (shutdown hooks:
  the outbox flush, then the tasks).
  After it returned, the teardowns still running (a shielded VM deletion, an
  implicit start's clean-up; `registry.TEARDOWN`) get 1 s to end on their own, then every asyncio task outside the
  supervisor is cancelled (0.5 s) and the pool closed (1 s).
  A cancelled task's open transaction rolls back; nothing is
  committed half way, and what was not committed the next daemon's reconciliation finds (a row left `deleting` keeps
  its reason).
  The outbox items are rows: an item not pushed yet is pushed by the next daemon.
  A daemon thread
  (`lifecycle.exit_watchdog`) stops the store and ends the process 10 s after the supervisor returned whatever still
  runs (a `limactl` thread of `asyncio.to_thread`), before launchd's own kill 20 s after SIGTERM.

## Coordination

- HOT-57 (guard of the network boundary): no change to the boundary, the firewall or `workvm install` besides the
  wrapper text; the boundary check stays in `guard_pass`, which now only catches per VM.
- HOT-51 (silent failures): `runner.alert task_failing` is a log line like the other runner alerts (08-monitoring.md
  §5); no metric or detector of its own is added here.
