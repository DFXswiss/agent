# HOT-38 – Decisions

Amended by [ADR-5856](../adr/5856-no-warm-vm-pool.md) (2027-01-02): there is no warm pool, and the task `vm-pool` is `vm-upkeep` now.

Workgroup VMs follow the golden although sessions rest on them, a runner refuses guests it no longer supports, and
unused goldens are removed.
Design: ADR-093 addendum HOT-38.

1. **Finding.**
   After release 37 VMs ran on three guest stands at once (0.2.0, 0.7.0, 0.12.0).
   The VM on golden 0.2.0
   could not serve the new runner (`speaker_unsupported`, `server/discover` refused `method_not_found`, the context
   export `not_found` with outcome `impossible`), and the release's operational test got no answer within 240 s. The
   switch (ADR-093) waited for every main session to be `suspended`: an `idle` session - one that had just answered -
   kept its VM, and so did a guest without the export route (`checkpoint_impossible`) until a member switched by hand.
   `image retire` was the only removal of a golden, so 22 instances of older goldens stayed on disk.
2. **Idle does not work.**
   An outdated VM moves as soon as none of its sessions works: the switch pauses its idle main
   sessions itself (new optional retire hook `pause`, registered by the prompts area: `Deliverer.pause`, the same
   guest `suspend` as after `decisions.idle.session_s`), then stops the VM - which takes the final checkpoints
   (`flush_vm`) - and the sessions continue on the new VM at their next prompt.
   It pauses only when nothing else keeps
   the VM, so no session is paused for a switch that cannot happen.
   Never paused: a session with an open prompt, the
   main orchestrator's session (its keys live in the VM), a child session (no checkpoint, never moved - unchanged
   from ADR-093).
   A working session is never touched; nothing is ended.
   Amended 2026-12-10: the hosted orchestrator's
   main session, which the hub marks `orchestrator_kept` (a suspend keeps its orchestrator, ADR-320 section 4), is
   paused too once the device keeps its orchestrator state; without that its VM stayed on the old golden after a
   runner release.
3. **Old guests: replace, do not export through a side door.**
   A guest below the minimum has no export route (or
   refuses it), and there is no other channel that yields the archive the restore checks (`archive.inspect`: session
   and task named, untrusted-archive rules).
   A runner-side copy out of the VM (`limactl shell`/`copy`) would bypass the
   guest's own export rules (session user, omissions, limits), could only be tested against guest builds that are no
   longer reproducible (0.2.0 exists in two variants) and would be code for a stand the runner gives up anyway.
   So the
   switch covers the `checkpoint_impossible` holds by itself when the VM's guest is below the minimum, no session on
   the VM works (all paused, idle ones paused first, no child) and each such session's context is already there (a
   cached checkpoint of the session or its task, the existing `fallbacks` hook - the checkpoint the restore would
   take).
   Such a VM serves nothing any more, so waiting keeps nothing usable.
   A session without any checkpoint still
   holds the VM until a member switches it by hand (HOT-24 unchanged).
   Logged `vm.guest_outgrown`.
4. **Minimum stand = 0.3.0** (`vm.guest_stand.MIN_GUEST`, the same value as `subagents.guest_features.CURRENT`): the
   runner adapts its answers to older guests down to that stand and to nothing older, and every 0.3.0 guest has the
   export route.
   Read from the VM's golden record like every other guest feature (`runner.golden.guest_version`);
   unknown or unreadable counts as below.
   **Only enforced while the newest ready golden reaches it** - a device that
   has not rebuilt its golden yet keeps working as before, since no VM there could do better.
5. **The minimum applies to every choice of a VM** (`VmManager.ensure_vm`): starts and resumes, preferences included.
   A session never lands on such a VM again; it gets a running, stopped or new VM of a supported guest, and a resumed
   session moves like after a switch (restored from its checkpoint).
   When the hub allows no further VM for the
   workgroup the start ends `capacity_exhausted` and the hub places it again - visible, instead of a session that
   hangs.
   The old VM itself is left to the switch.
6. **Clean-up: everything but the current and the previous golden** (`vm.golden_cleanup`, task `vm-pool`, at most
   every 10 min; since 2026-12-26 the previous one goes as well, rule E-96): a `retired` golden that no VM (not `deleted`) names is removed - instance, row, build record.
   Kept:
   the current one, the previous one (the way back while a release is judged), every golden in use, and everything
   while a release runs (the store's build lock is taken or a row is `building`).
   The lock is only probed, never held
   across the deletions, so a release starting meanwhile is never refused `image_busy`.
   The instance goes before the
   row: a failed deletion leaves the row for the next pass and never an instance without a row.
   A shared cache
   (`cache-golden-*`) is never deleted, only its row.
7. **Figures.**
   `status` prints `runner.status.golden` per golden version (guest version, state, VMs, supported, role,
   bytes) and `runner.status.goldens` (count, bytes, unused, unused bytes, minimum, VMs below it); `doctor` gains
   `guest_stand` (warn `guest_unsupported`) and `golden_disk` (warn `unused`).
   Both read the store and the Lima home
   only (allocated blocks of the instance directories), no `limactl` call.
8. **No guest change, no contract change** for points 2 to 7 and 9 to 10, except the amendment of 2026-12-10 to
   point 2: the device state's session entry gains the optional field `orchestrator_kept`
   (`contracts/changes/ADR-320.md`, section "2026-12-10").
   The test workgroup of point 11 adds optional fields,
   `contracts/changes/HOT-38.md`.
   The hold reasons and the `vm_state` fields stay as they are: an
   idle session that cannot be paused is reported `session_active` as before.
9. **Missing instance (observed 15:20).**
   The stop path put a VM whose instance was gone back to `running`, so the
   health probe looped (`unhealthy_restart`, `vm_flushed checkpoints=0`, `unhealthy_stopped
   code=lima_instance_missing`).
   Now `_stop` deletes the row on `LimaNotFound` and queues a rebuild; the rebuild runs
   in the pool task and not in `_stop` itself, because `_stop` also runs under the pool's slot lock (an LRU stop to
   free a slot) where making a VM would wait for itself.
   The rebuild queue lives in memory: after a daemon restart
   the startup reconciliation deletes such rows anyway, and the next session start clones a VM.
10. **`agent-runner vm replace`** reuses the switch of ADR-093 instead of a second procedure, so the same holds
    apply (a working session, a child, an incomplete checkpoint).
    The command only stores the request: the daemon
    owns the VMs and their locks; a CLI process never stops or clones a VM beside it.
11. **Test workgroups** ("tests gehören doch in eine eigene VM"): decided and justified in ADR-112 - the mark goes
    with the workgroup's placement through hub, device state, runner, CLI and web.
