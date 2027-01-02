# HOT-25 decisions

A power cut at the site restarted every device.
The hub came back cleanly; the runner of the platform device needed
three repairs by hand: a fatal `origin_seq_conflict`, the volume of the work VM slots under the wrong mount point (the
work VM task failed in a loop), and a main session left `working` in a stopped VM, which never got its next prompt.
Each is closed as a class (rule [E-19](../KONZEPT.md#e-19)); nothing beyond that is added ([E-25](../KONZEPT.md#e-25)).

1. **The store's commits are durable on macOS.**
   `fsync()` on macOS does not empty the drive's write cache; only
   `F_FULLFSYNC` does (fsync(2)).
   PostgreSQL's default `wal_sync_method` there is `open_datasync`, and its manual
   ("WAL Reliability") names `fsync_writethrough` for macOS.
   `store.cluster.start_store` checks the value at every
   start and sets it with `ALTER SYSTEM` and `pg_reload_conf()` when it differs (a reload setting: no restart, so a
   command that opens the store beside the running daemon never stops its cluster), so the setup and every existing
   installation (an update restarts the daemon) run with it; a value that does not hold within 5 s is
   `store_not_durable` and the daemon does not start.
   Only the device's own tools (`device_tools()`, the default of
   `Host`) do this: test tools that hand out a shared server change nothing there.
   - Measured on a runner device (Apple silicon, internal SSD), 600-byte inserts, one commit each: one writer
     0.10 ms → 3.8–4.8 ms per commit (≈ 9 600 → 210–260 commits/s); four writers ≈ 23 500 → ≈ 510 commits/s; eight
     writers ≈ 16 500 → ≈ 1 100 commits/s (group commit).
     The runner commits per state change and per outbox item,
     a few per second and session, far below that.
   - Rejected: `synchronous_commit = off` or a battery assumption (both lose acknowledged commits by design); a
     setting in `postgresql.conf` of the legacy `agent_cli.pg` (legacy code stays untouched).

2. **A conflict left by a power cut repairs itself; a real one stays fatal.**
   The store lost its newest commits, the
   hub already held them, and the store numbered new items the same; the first push after the start meets `409
   origin_seq_conflict`.
   The hub does not name the disputed item, and the store may still hold items the hub has
   (identical bytes, answered `replayed` with the hub's position as `acked_through`, which may lie beyond the batch:
   only the batch counts as acknowledged).
   A conflict on several items is therefore narrowed by single-item pushes
   (`conflict_probe`) until one item meets it; only items from that one on move.
   The runner takes the hub's position
   when all of this holds: no push of this daemon run stored anything (only `replayed` answers) and none was repaired (a lost tail shows up at the very first push; a second device with the same
   identity shows up later, or again after a repair), the first item after `pushed_origin_seq` is
   `pushed_origin_seq + 1` (no hole), and `GET /v1/device/state` (`active`) puts the hub at or past that item and at
   most `LOSS_LIMIT` = 500 items (one batch) ahead of `pushed_origin_seq` (a power cut takes the last moments; a
   store from an old backup is hours behind).
   Then `outbox.adopt_after_loss` moves every unacknowledged item by the
   difference (highest first, bodies sealed again for the new storage context, sealed events kept like `realign`),
   sets `pushed_origin_seq` to the hub's position and appends the audit `runner.alert`
   `{alert: "outbox_conflict_recovered", value: <lost items>}` (target `outbox`/`origin_seq_conflict`); the log says
   `runner.alert outbox_conflict_recovered pushed=P hub=L lost=N`.
   An unconfirmed position is retried.
   Every other
   conflict is fatal as before, with `runner.sync conflict_fatal reason=after_answer|not_contiguous|hub_behind|
   too_far`.
   - Hub contract: unchanged.
     `runner.alert` takes any `alert` code of the pattern `^[a-z][a-z0-9_]*$` with an
     integer value (`contracts/audit/runner.alert.json`, `agent_hub.outbox.bodies.RunnerAlert`), so the new code
     needs no hub release and no guest version (no guest contract is touched).
   - Accepted risk: a store restored from a backup taken seconds before, whose device then lost nothing else, looks
     like a lost tail and is repaired the same way – which is also the right outcome for it.
   - What the lost commits recorded locally (a session state, a delivery mark) comes back with the next reconcile
     against the hub's desired state; the hub's copy of the lost items stays authoritative.

3. **The volume of the slot homes hangs at its place after every restart.**
   The custom mount point of `diskutil apfs
   addVolume` does not persist (observed: the volume came back under `/Volumes/AgentWorkVM`).
   `workvm install` writes
   `/etc/fstab` `UUID=<volume UUID> /var/agent-workvm apfs rw` (replacing other lines for that UUID or mount point),
   and mounts a volume that hangs elsewhere back (`diskutil unmount`, `diskutil mount -mountPoint`) instead of adding
   a second one (the old `install` would have, since it only looked at the mount point).
   The volume is found by name
   in `diskutil list -plist`: diskutil(8) does not accept a volume name as a device.
   - Existing installations: running `workvm install` again is the update step (`work-vms.md` §3); `doctor` warns
     `workvm_volume fstab_missing` until it ran.
     Package installations (ADR-074) configure no work VMs, so their
     maintenance daemon is not changed.
   - The daemon runs unprivileged and cannot write `/etc/fstab`.
     It checks that the volume of that name hangs at the
     mount point (`diskutil list`, cached for a minute, every 10 s while it is away), logs `runner.workvm
     volume_missing` at the start, offers no work VM while it is wrong (`WorkVms.available`), and `doctor` fails
     `workvm_volume missing|not_mounted|unreadable`.
     `workvm status` prints where it hangs.
   - **Addendum 2026-12-04: the daemon mounts the volume back itself.**
     The volume was unmounted twice while a
     device ran (the probable trigger: macOS preparing an update unmounts and mounts volumes) and stayed away for
     hours until a person mounted it; every start failed `workvm_unavailable` meanwhile.
     The owner ordered that the
     runner mounts a missing volume back itself, raises an alarm and lets no session fail on it.
     So the sudoers rule
     of `workvm install` now also lets the runner account run as root exactly `diskutil unmount <UUID>` and `diskutil
     mount -mountPoint /var/agent-workvm <UUID>` of this one volume (`volume.daemon_commands`, through `sudo -n`; every
     word is checked to be a plain path or name, so the rule cannot widen).
     This is the one new sudo right; it
     replaces the earlier statement that the daemon gets no new sudo right, for these two commands, and goes beyond
     E-25 by the owner's order.
     The daemon takes a fresh look first in every round (`volume_pass`, never the cached
     answer, before the retried reconciliations too), mounts back, alerts (`runner.alert workvm_volume`, the gauge
     `agent_runner_workvm_volume_ok` and the rule `agent-runner-workvm-volume`), and while the volume is away every
     pass that stops or deletes VMs is held (Lima lists no instance, a job list fails and a deletion counts as done
     then): the slot pass, the start reconciliation of the work VMs and of the test runs, the idle pass, the idle pass
     of the platform browser sessions with its sweep of browser VMs, the pressure pass, the sweep, the warm pool
     refill, the pool part of giving way to a workgroup VM and the credit passes of the reconcile step.
     These holds
     read the answer of the round's look.
     Every deletion a pass decides because something is absent waits for a fresh
     look (`WorkVms.volume_gone`, log `deletion_held`): an instance the slot pass does not find, a leftover of the
     start reconciliation, a row the sweep finds `deleting`, the orphans of the sweep and the reconciliation, a VM the
     idle pass would stop and the VM of a test run the test runs' reconciliation would delete because its job list
     cannot be read.
     It is held when that look does not find the volume in place (`cause=volume_not_in_place`) and
     also when any look found the volume away since the pass began to gather that evidence (`cause=volume_was_away`,
     the away-since rule): a look that mounted the volume back answers "in place", while the listing taken before it
     lacked every instance.
     The away-since rule records only the runner's own looks, not an unmount and remount by
     something else between the evidence and the look - exactly the trigger above (Review 1 of #604).
     A check of what
     hangs at the mount point (device and inode of its root) does not see it either: the same APFS volume mounted back
     keeps its device node and the root inode 2, so it was dropped.
     Instead the absence is confirmed on the volume
     itself after the look (`WorkVms.instance_gone`): an instance a listing lacked goes only when its slot, listed
     again after the look, lacks it too (`cause=instance_present` when it names the instance, `cause=relist_failed`
     when that listing fails for any reason, `cause=not_relisted` when its slot was not listed again right after the
     look - the slot pass and the leftovers of the start reconciliation whose instance is missing).
     Every slot that
     lacked an instance is listed again at once (each in a thread, outside the VM locks) right after the pass's look,
     in the call of `WorkVms.volume_gone` that takes it, whichever deletion of the pass asks for the look first - so no
     deletion of any kind stands between the look and the second listings, in every pass.
     Before, a later slot's
     second listing waited for the deletions of the earlier slots' VMs; and after that, the deletion of an older run
     or browser VM (or of a row left `starting` or `deleting`) of the start reconciliation took the look through
     `volume_gone` alone while the second listings waited for the first VM whose instance was missing: an unmount
     during that deletion emptied them and the task VM went too (Review 1 of #604).
     A job list that
     failed is asked again after the look, and a job it names keeps the VM (the idle pass) or the run's log (the test
     runs' reconciliation).
     One more fresh look follows the second listings and a job list that fails again
     (`WorkVms.volume_left_since`) and holds them when the volume went again meanwhile (`cause=volume_not_in_place`,
     `cause=volume_was_away` when a look found it away since that read again began, `cause=look_failed`).
     A row left
     `deleting` and an orphan are not decided on an absent instance and need no second listing.
     What stays open is an
     unmount and a mount back by something else both between the beginning of the second listings (or of the job list
     asked again) and the look after them; the next round decides again on a new listing.
     The looks fail closed: until a look returned the
     evidence counts as "not in place", and a look that raised holds every deletion decided on that evidence
     (`cause=look_failed`, logged once): the whole pass for the slot pass, the start reconciliation and the sweep, that
     VM or run for the idle pass and the test runs' reconciliation - before, the next VM of the pass found the
     evidence marked looked and in place and was deleted without any look.
     The pass decides again in the next round
     on a new listing.
     A pass whose evidence is complete before its first deletion (the slot pass, the start
     reconciliation, the sweep) looks once, not once per VM; the sweep looks outside the VM locks.
     The one exception
     is the boundary guard (`guard_pass`): a boundary that no longer holds tears every VM down at once, whatever the
     volume.
     The teardowns of one VM that its own event decides (a release, a pause or the end of its session, the
     end of its task, test run, login or CI job, the failed start of a new VM, a resize, a start that makes room - by
     deleting a pool entry or a stopped VM only while the volume is in place) are
     no passes and go on - the failed start of a stopped VM is held, as the end of this point says; an instance a
     deletion leaves on the volume is deleted by the sweep as an orphan once it is back (point
     4).
     A start waits up to 90 s for the volume, a tool call not (13-work-vm.md §6).
     So does the resume of a stopped
     VM: before, it went ahead without the volume, Lima found no instance and the start deleted the VM with the disk
     the session kept (Review 2 of #604).
     Now it waits, gives no pool entry's slot back while the volume is away, and a
     start that finds no instance deletes the VM only when `instance_gone` lets it go (`deletion_held step=resume`).
     Review 2 of #742: a start of a stopped VM that fails otherwise, for no transient reason, deletes it only with the
     volume in place (the cached answer and a fresh look; else `deletion_held step=resume`, the VM stopped again); the
     row goes back from `starting` to `stopped` also when the caller is cancelled during the looks, where the slot
     pass deleted the VM before; a new start that waits in the queue gives no pool entry's slot back while the volume
     is away either; and a hold whose cause is not the volume (`relist_failed`, `instance_present`) is answered that
     the stopped VM could not be started yet and is kept, no longer that the volume is not mounted.
     Review 1 of #759: the row goes back to `stopped`, shielded, also when the caller is cancelled during `limactl
     start` or the ready check (the instance stopped once `limactl start` has ended, log `resume_cancelled`) or during
     the stop of a start kept for a transient reason, where it stayed `starting` and the slot pass deleted the VM
     (`start_interrupted`), or between the queue's update to `starting` and the start (the admission, the removal
     from the queue's mirror, the wait for the VM's lock); the update to `running` after a start that succeeded is
     shielded too; and a new start in the queue deletes no stopped VM for its disk while the volume is away.
   - `uninstall` removes the entry with the volume and reports one that stays (`fstab`).

4. **Deleting a work VM is idempotent.**
   A slot without its home has no Lima home and so no instance:
   `SlotCommand.sync_runner` answers `list` with no instance and `delete` like `limactl` for a missing instance
   (`Lima.delete` returns False, the row becomes `deleted`), without running the wrapper.
   The reconciliation and the
   sweep also catch a failing `limactl list` per slot (`list_failed slot=<n>`) and a failing orphan deletion in the
   reconciliation (`orphan_delete_failed`), so one broken slot never ends the work VM task.
   An instance on the
   volume while it hung elsewhere is found again as an orphan once the volume is back and deleted by the sweep.

5. **No main session stays `working` in a dead VM.**
   The VM reconciliation marks a VM whose instance does not run as
   `stopped`; a main session still `agent_starting`, `prompt_delivering`, `working` or `idle` there has no agent
   process.
   The hub's state machine (`agent_hub.sessions.derive.step`) reaches `suspended` only from `idle` and leads a
   start state only forward: a `working` session reports `idle` then `suspended`, an `idle` one `suspended` (reason
   `device_restart` both), a start state fails `device_shutdown` like an earlier interrupted start.
   `SessionService.vms_stopped`
   (task `guestlink` after `vms_lost`, and at the end of every reconcile) moves it to `suspended` with the reason
   `device_restart` (a free reason code of `session_transition`, no contract change).
   It is not resumed on its own VM: once that VM runs again, the guest reports the session `failed` with `agent_exited` (its pane is gone) and refuses every resume of it, and the runner passes that report on unchanged.
   The hub decides what follows: a turn the stop cut off gets the hub's attempt (ADR-371, addendum of 2026-12-04), which also takes a prompt that waits, and a session whose turn had ended leaves the task waiting until its next prompt or a conflict notice of its pull request starts a new main session restored from the newest checkpoint (ADR-076, addendum of 2026-12-14).
   A due run of the task's monitor starts one as well while the mode `monitor` is on (ADR-940 section 3), unless a person stopped the session or the monitor itself had started it.
   Sessions
   with a running start or stop task and sessions in a deleted VM
   (`vms_lost`, ADR-087 section 3.7) are left alone.
   A child session is not suspended: nothing continues its cut-off turn, so `vms_stopped` fails it `guest_unreachable` (`device_shutdown` in a start state) and its parent is told.
   A child whose newest instruction has ended is left alone, also while a turn typed into its pane was running, so its parent still reads that answer (RUN-04 item 24 names the exact rule).
   A session without a Claude session ID yet is treated the same way.

6. **Tests.**
   Real PostgreSQL throughout: the cluster durability with a real `initdb` cluster (set once, checked at
   later starts, refused when it does not hold); the unclean shutdown (items pushed, the store loses the last ones
   and their acknowledgement, new items take their numbers, a new push loop repairs and the hub keeps its items) and
   every fatal reason; the fstab, mount point and idempotent deletion with the recording `diskutil`/`limactl`
   doubles and the real `SlotCommand` on a missing home; the restart with a working session whose waiting prompt is
   then delivered with `--resume`.

7. **Independent review (fresh context), findings and how they were handled.**
   - hoch, hub refuses `working → suspended`: fixed (item 5); the test checks each reported step with `derive.step`.
   - hoch, a partly lost tail would duplicate items: fixed (item 2, single-item narrowing, acknowledgement up to the
     batch end), with a test of exactly that case.
   - mittel, the restart in `start_store` could stop the daemon's cluster under a CLI command: fixed (reload).
   - mittel, the mount-point check did not identify the volume and the fstab check accepted any line: fixed (name in
     `diskutil list`, UUID entry); an unreadable fstab is a warning.
   - mittel, "once per process" is a heuristic; a second device with the same identity is taken in once per restart:
     kept.
     Such a device meets a fatal conflict at its next stored push or the other device does, so the double
     identity still stops syncing and the hub loses nothing.
     A clean-shutdown marker would add a mechanism nobody
     ordered (E-25) and cannot tell a daemon crash from a power cut.
   - niedrig, "counts as deleted" relies on Lima's `Ignoring non-existent instance` text: kept; `Lima.delete` reports a
     missing instance only that way, and `test_shell` runs the real `Lima.delete` against it.
   - niedrig, existing installations need `workvm install` once more: documented as the update step (`work-vms.md`);
     `doctor` warns until it ran.
   - niedrig, the health pass may leave a VM `stopped` for a moment: its sessions were failed `guest_unreachable`
     before; accepted.

Not checked on hardware (no power cut in a test): that macOS mounts the volume by the fstab entry at boot (fstab(5)
documents it; the operator's manual repair used exactly that entry) and the durability gain of `F_FULLFSYNC` itself.
