# ADR-724: A closed task leaves nothing on the runner device

Status: Accepted (2026-12-07)

- [KONZEPT](../KONZEPT.md): [E-62](../KONZEPT.md#e-62), [Idee 39](../KONZEPT.md#k-idee-39), [§5](../KONZEPT.md#k-5)
- Deviates from DESIGN.md: no
- Summary: When a task is closed, the runner removes everything the task left on its device - store rows, scratch and cache files, the session directories in the guests of its workgroup VMs - once nothing of it runs and nothing of it is owed to the hub, reports it with the audit `runner.task_wiped`, and retries a failed wipe until it succeeds, loudly (log alert, counter and Grafana rule, audit `failed`). The encrypted history on the hub stays.

## Context

- Rule E-62: a runner device is only hardware. What a task leaves on it after the task is closed is data the device no
  longer needs: operation results in plaintext (`runner.operation.result`, for example the rows of a `dfx.debug`
  query), prompt and read events, checkpoints in the cache, per-operation scratch with exported workspaces, merge
  preparations, Mac and work VM records. Before this decision a closed task's rows stayed in the runner store for good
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

- The desired state names a task closed with `task_closed: true` on its sessions (the flag of ADR-080 §5). The
  reconcile step `task_wipe` (order 90, after every step that ends sessions, VMs and operations;
  `taskwipe/reconcile.py`) records it in `runner.task_wipe` (store migration `0072_task_wipe`) and drops the record
  when the desired state lists the task open again (reopened).
- The wipe of a recorded task waits while the desired state still lists one of its sessions, and while a precondition
  holds (`taskwipe.wipe.GATES`): a session that has not ended; a live work, browser or test VM, a live workgroup VM made
  for it (ADR-112) or a dedicated Mac that is not released and erased; a running operation; a due or not uploaded
  checkpoint; usage not yet written to the outbox; a pull-request link or involvement not registered at the hub. Each
  of them is ended by its existing path; the wipe only waits. The preconditions are checked again inside the deleting
  transaction, so a session that started meanwhile keeps everything.

### 2. What goes

In this order, so a failure leaves the IDs the next attempt needs (`taskwipe/wipe.py`):

1. The task's IDs: the task, its sessions, operations, checkpoints and logs, events (prompts, read events, operation
   results, platform prompts) and the workgroup VM each session ran on.
2. The session directories in the guests: the new guest control action `purge` (`POST /v1/sessions/{id}/control`,
   `control_routes/purge.py`, `SessionManager.purge`) removes an ended session's directories (workspace with its
   checkouts, transcript, downloads, temporary files), harness file, meta file and user at once - the removal of the
   ADR-539 cleanup without its grace time. A gone VM took them with its disk. A stopped VM or a guest before this change
   (`taskwipe.guest.PURGE`, change file `contract_changes/ADR-724.json`) cannot be asked: such sessions are counted
   `guest_left` and leave by the ADR-539 cleanup.
3. Files below the runner home: every entry directly below `<home>/tmp/` (the per-operation scratch `op-<operation>`)
   and `<home>/contexts/` (the checkpoint cache `<object>`) whose name holds one of the IDs, counted before and checked
   gone after; never through a symbolic link. In the bulk-file pool, never on the event loop.
4. In one transaction: every row of every table of the schema `runner` (but `task_wipe` and `schema_version`) one of
   whose `uuid` columns, or `text` columns named `*_id` or `*_key`, holds one of the IDs - the table list is read from
   the catalog, so a table added later is covered without a change of the wipe, and a test fails until the new table
   is named as covered or as holding no task's data; tables that reference others go first, so the count includes the
   rows of cascades. An ended erase record of the task's Mac keeps its box and loses its link to the Mac. Then the
   record of `task_wipe` and the outbox item `audit` `runner.task_wiped` with result `ok`.

### 3. Report and failure

- The audit `runner.task_wiped` (target `task:<task>`) carries counts and a closed code only:
  `{rows, entries, bytes, guest, guest_left, attempts, reason}` - never a path, a name or content
  (`contracts/audit/runner.task_wiped.json`).
- An attempt that fails - any exception, a file that cannot be removed or is still there, a guest that cannot be
  reached - records `failed` with a closed code (the runner error code, the error number's name, `files_left`,
  `error`), and is retried after `30 s * 2^(attempts-1)`, at most hourly, until it succeeds. A precondition that still
  holds a day after the close counts as a failure `held_<precondition>` and is retried the same way.
- Each failed attempt is loud: the log line `runner.alert task_wipe_failed task_id=… attempts=… reason=…`, the device
  counter `agent_runner_device_task_wipe_failures_total` with the Grafana rule `agent-runner-task-wipe-failed`
  (critical; any failure within two hours, so it stays while the hourly retries fail) and, for the first failure and
  every new reason, the audit `runner.task_wiped` with result `failed`, visible at the hub.

### 4. What stays

- The encrypted history on the hub: events, checkpoints, logs. A reopened task restores from the hub's newest
  checkpoint as on any other device (ADR-072).
- Outbox items already written (sealed; the retention task deletes each an hour after the hub acknowledged it) and
  items held for a newer key epoch (`outbox_held`, the same once pushed). Their bodies cannot be told apart by task
  without opening them, and they are the device's channel to the hub.
- The content-addressed blob store and git trees (`contexts.gitpart`, `contexts.gittree`): shared by every task of a
  repository, keyed by content, encrypted under the storage key and bounded by their own retention.
- The daemon log: IDs and codes, never content (its own rotation bounds it).
- The session directories a guest could not be asked to remove (`guest_left`), until its ADR-539 cleanup.
- Rows of shared scope (organizations, workgroups, persons, VMs and boxes of the device) are not the task's.

## Consequences

- A hub before this change refuses the outbox item (`rejected`, HOT-44); the runner logs it and raises `runner.alert
  outbox_item_rejected`. Roll out the hub first.
- The purge reaches a workgroup VM only with its next golden; until then its sessions leave by ADR-539.
- A reopened task on the same device restores its conversation from the hub; the device keeps no local copy of the
  newest checkpoint for it any more (the cache of ADR-072 §4 kept the newest checkpoint of every task).
- Not chosen: a list of tables in the wipe (it would miss every table added later); deleting the outbox items of the
  task (they are what the hub has not acknowledged yet); wiping while a session still runs (it would lose its work).
